# Phone access and background services

Start with the [local walkthrough](../README.md#try-it-on-one-mac) on the server.

**Keep the whole service private.** Anyone who can enable typing can act as
the connector user. View-only mode prevents accidental keystrokes. Tether
has no individual user accounts.

Copy [config.example.yaml](../config.example.yaml) to `config.yaml` if needed.
Set a strong `server.auth_token` before connecting other devices. Restart
the server and connector after changing the token.

Empty and `change-me` disable token checks. The token protects
WebSockets and selected HTTP routes. History, replies, uploads and attachment
downloads still rely on your network or proxy for access control.

The browser remembers the token locally. Chat history lives in SQLite and
uploads live on disk. The relay does not save terminal output in chat.
Browser speech services and external routines may send data to their providers.

## Connect a phone and a second computer

For one computer and a phone, follow steps 1 and 2, then open **Terminals**.
The steps below connect a second computer directly to the same server.
If the server can log in to it with an SSH key, you can use
[Connect over SSH](rooms.md#reach-a-computer-over-ssh) instead.

1. **On the server**, make the loopback service at `127.0.0.1:4444` reachable
   through a private HTTPS reverse proxy on your trusted network. Forward
   WebSockets and preserve the original Host header. For a custom domain,
   add the hostname to `server.allowed_hosts` and restart the server.
2. **On your phone**, join that network and open the private HTTPS address.
   The phone's own `127.0.0.1` cannot reach the server.
3. **On the second computer**, install [uv](https://docs.astral.sh/uv/) and
   [Zellij](https://zellij.dev/). Open the same private Tether address.
   Choose **Machines → Connect a computer → Directly** and enter a unique
   name such as `laptop`. Leave the extra options off for existing terminals.
   For coding agents, enable them and enter each project’s full path.
   That path only sets the agent’s working folder.
4. Choose **Show command**, leave **Install and connect** selected and
   choose **Copy command**. In any folder on the second computer, open a
   terminal as the user who owns the sessions. Set `TETHER_TOKEN` privately
   there first if required. Paste the command and run it. The one-time
   download from Tether on GitHub installs `tether-term` for that account.
   It starts only the connector. No Tether checkout is needed.
5. Enter any proxy username and password when the terminal asks. This login
   is separate from the Tether token. Leave the connector running.
6. **On the phone**, open **Terminals** and look for **studio** and **laptop**.
   Pick the machine first, even if both sessions have the same name.

If a machine is missing, check the connector output, address, token and proxy.
If the machine appears with no sessions, run `zellij list-sessions` there as
the connector user. Check projects and providers in **Machines**. A coding
CLI may still need a login. Keep credentials out of the form and URL.

### Reconnect without installing

Choose **Reconnect** on the command screen to keep the same settings and
skip the download. Use this if `tether-term` is already on PATH or uv reports
an existing installation. Stop any connector using that name first.

- If the terminal can’t find `tether-term` after a uv tool install, replace
  the first word of the Reconnect command with `"$(uv tool dir --bin)/tether-term"`.
- If you can’t reach GitHub but have a Tether checkout where you’ve already
  run `uv sync`, open that checkout and put `uv run --offline` before the
  Reconnect command. You still need a connection to your Tether server.

## Run in the background on macOS

Run these commands in the Tether checkout on the server. The installer
loads the server and, when Zellij is on PATH, the local
connector. Stop foreground instances first. For an existing installation,
see [migration](terminal-migration.md) before switching. The installer
leaves existing routine agents alone.

```sh
bash deploy/install.sh
scripts/tetherctl status
scripts/tetherctl logs term
scripts/tetherctl --help
```

Remove the agents with `bash deploy/uninstall.sh`. For terminal access alone,
use the [foreground setup](../README.md#try-it-on-one-mac).

## Check the connection

| What you see | What to check |
| --- | --- |
| The page loads but never connects | Forward WebSocket upgrades and preserve the original Host header. |
| A machine appears but a session is missing | Check the session name. Tether accepts letters A-Z and a-z, digits, dots, underscores and hyphens, up to 128 characters. |
| The desktop terminal shrinks | Zellij uses the smallest attached screen. On your phone, choose **Switch session** in Terminals or **Detach** in a room. |
| Chat says no routine is listening | Terminals work independently. For tasks, [choose a routine](../ROUTINE_PROTOCOL.md#what-answers-chat). |
