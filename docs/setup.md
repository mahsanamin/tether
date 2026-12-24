# Phone access and background services

Start with the [local walkthrough](../README.md#try-it-on-one-mac).
Run commands from the checkout on the indicated machine.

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
Use one server. Each additional computer connects **out** to that server.
Choose **Machines → Connect a computer**. Choose **Directly** to run
the command on that computer, or **Connect over SSH** to run it on the
server. See [the SSH checks](rooms.md#reach-a-computer-over-ssh). The
browser builds the command locally. Credentials stay out of the form.

Leave both options off to use existing terminals. For coding agents,
enable the option and add one or more folders by absolute path. The
label for each folder appears as a project in Rooms. **Show command**
uses the current server address. Run the command in the indicated Tether
checkout and leave it running. Check the projects and providers under
**Machines**. A registered connector can still need a CLI login.

1. **On the server**, make the loopback service at `127.0.0.1:4444` reachable
   through a private HTTPS reverse proxy on your trusted network. Forward
   WebSockets and preserve the original Host header. For a custom domain,
   add the hostname to `server.allowed_hosts` and restart the server.
2. **On your phone**, join that network and open the private HTTPS address.
   The phone's own `127.0.0.1` cannot reach the server.
3. **On the second computer**, install uv and Zellij and get a Tether checkout.
   Use the account that owns the sessions. If the server requires a token,
   configure the matching `TETHER_TOKEN` locally. From the checkout, replace
   the example host below with the same private hostname you opened on the phone.

   ```sh
   uv sync
   uv run tether-term --machine laptop --url wss://tether.example.com/ws/terminal
   ```

4. **On the phone**, open **Terminals**. Look for **studio** and **laptop**.
   Pick the machine first, even if both sessions have the same name.

If a machine is missing, check the connector output, address, token and proxy.
Use a distinct name for each machine. If the machine appears with no sessions,
run `zellij list-sessions` there as the connector user. Running the full
installer on the second machine would start another server. If the HTTPS proxy
uses Basic authentication, the connector asks for the proxy username and password
in the terminal. Keep credentials out of the URL. The proxy login is separate
from the optional Tether token.

## Run in the background on macOS

The installer loads the server and, when Zellij is on PATH, the local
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
