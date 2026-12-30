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

## Install and update with uv

To run Tether without a checkout, install it as a uv tool from this project's
GitHub archive. Don't install `tether` from a package registry. That name
belongs to an unrelated project.

```sh
uv tool install --no-config --python 3.12 'https://github.com/mahsanamin/tether/archive/971516dd77448c453ce42e0adfac3bdfe30a1565.zip'
tether
```

This copy keeps `config.yaml`, `tether.db` and uploads in `~/.tether`, so an
update leaves them in place. A checkout still keeps them beside the code.

```sh
tether --version
tether update --check
tether update
```

`tether update` installs the latest official `main` over the copy you ran it
from. It doesn't start or restart anything, so restart running `tether` and
`tether-term` processes yourself. It refuses checkouts, forks, installs with
extra packages or uv settings, and SSH pairings. To replace a pairing, forget
it in Tether and pair again.

### Repair an install that crashes on start

Older uv installs stop with `Directory '.../site-packages/web' does not exist`
before they read any argument, so they can't update themselves. Run this once
in the same account. It replaces the tool's commands.

```sh
uv tool install --no-config --reinstall --python 3.12 'https://github.com/mahsanamin/tether/archive/971516dd77448c453ce42e0adfac3bdfe30a1565.zip'
```

After that, use `tether update`. If you installed from a moving archive such
as `refs/heads/main.zip`, `tether --version` may show `unknown` until your
first update pins a revision.

## Sign in with Tailscale Serve

Use this option to open Tether with the Tailscale account on your device.
Every listed login reaches the same workspace. With token checks off, each
has full owner access immediately. If you set a token, Tether still asks for
it on a new browser. [Room files](room-files.md) work with verified Serve
login alone, including through a signed-in custom browser hostname.
[Join room](rooms.md#join-room-from-a-running-session) and member invitations
also work with Serve login alone. The running session connects through the
configured Serve address, including when you use a custom browser hostname.

1. Keep the server on `127.0.0.1:4444`. Remove any old proxy upstream to
   Tether. Use Serve on your private tailnet and keep the backend private.
2. In the gitignored `config.yaml`, uncomment the `server.tailscale` block
   from [the example](../config.example.yaml). Set `host` to the exact
   lowercase DNS name and port sent in the public Host header, such as
   `relay.tail.example:8443`. Choose a nondefault HTTPS port so browsers
   include it. Leave out the scheme and path.
3. List each full email login under `allowed_logins` with the exact spelling
   Serve sends. No wildcards, aliases or case folding apply. Devices without
   a user login, including tagged nodes, cannot sign in.
4. Set `proxy_key` to 32 fresh random bytes written as 64 lowercase hex
   digits. You can generate it privately with Python's `secrets.token_hex(32)`.
   Quote the value. Restrict access to the file and restart with `uv run tether`
   or the installed server job.
5. Configure Serve at the root. Replace `PORT` with the HTTPS port and
   `KEY` with the same private value. Keep the trailing slash.

   ```sh
   tailscale serve --bg --https=PORT http://127.0.0.1:4444/KEY/
   ```

   The command and `tailscale serve status` can reveal the key. Keep shell
   history, logs and status output private. If exposed, replace the key in
   both places. Never put it in a client URL.

Open `https://relay.tail.example:8443/` using your own host and port.
Verify that an allowed device connects and an unlisted account gets 403.
For [tether-room and tether-mcp](mcp.md), set `TETHER_MCP_URL` to
`wss://relay.tail.example:8443/ws/ui` even on the server. Invitations use
that same Serve address. Remote connectors use `/ws/terminal` and
enabled routines use `/ws/routine` on the same WSS host. Each client needs
an allowed device login and its usual credentials.

Only native health probes (`GET /health`), terminal connectors including the
SSH manager, and enabled routine sockets may use the loopback address
directly. The host must be trusted because local processes can reach these
services. Direct browser access and direct owner and member sockets are
refused. Before turning Serve login off, remove both the Serve route and
any custom browser proxy. Then remove the whole mapping, restart and
restore a private access path before connecting other devices.

### Join a running session with two owner logins

By default, the running session must use the same Tailscale login as the
browser that invited it. If you control both accounts and already use Serve
without an app token, you can let either account accept the other's
[running session invitation](rooms.md#join-room-from-a-running-session)
without comparing a code in Tether.

In your existing `server.tailscale` block, keep `host`, `proxy_key` and any
`browser_host`. Set these two fields with your own exact logins and restart
Tether.

```yaml
allowed_logins: ["owner@example.test", "second@example.test"]
shared_owner_join: true
```

The setting defaults to `false`. Enabling it requires exactly two distinct
allowed logins or the server refuses to start. An active app token prevents
cross-account joins even with this option enabled. Both logins still have
owner access to the whole workspace.

Tether checks the selected conversation and its exact live Zellij tab.
Manual prompts and sessions without a verified tab still require the
inviting login. Only the login that joined can reuse that member key.
Turning the setting off stops new cross-account joins. To end an existing
membership, choose **Revoke** in the room.

### Use a private browser hostname

To keep an address like `https://tether.private.example/#machines` when you
sign in, reload or copy a link, set up Serve above first. The browser must
be able to reach both private HTTPS addresses with valid certificates.

1. Add `browser_host: "tether.private.example"` alongside `host` under
   `server.tailscale` and restart Tether. Use a different lowercase DNS name,
   without a scheme, path or port. Leave the Serve settings unchanged.
2. Serve only this name on your private HTTPS proxy on port 443. Forward
   HTTP and WebSocket requests to the loopback listener with the original
   path, without the Serve key. Set exactly one `Host` to the configured
   browser name and one `X-Forwarded-Proto` to `https`. Preserve the
   browser's Origin, fetch metadata and cookies. Pass Set-Cookie back.
   Strip `Tailscale-*`, `Forwarded`, `X-Forwarded-Host` and
   `X-Forwarded-Prefix`. Client IP headers grant no access. Keep caching
   and request body or cookie logging off.
3. Open the custom address on an allowed device. The browser checks your
   account through Serve in the background. Enter the usual app token
   if prompted. Connector commands and invitation files still use Serve.

If sign-in stops, check that the device can open the Serve address, its
login matches the list and the browser accepts cookies on the custom site.
Choose **Try again**. A restart clears browser sessions. Open tabs sign in
again before reconnecting. To return to Serve alone, remove the custom
proxy, omit `browser_host` and restart.

## Connect a phone and a second computer

For one computer and a phone, follow steps 1 and 2, then open **Terminals**.
The steps below connect a second computer directly to the same server.
For automatic reconnection, [enable the SSH manager](#enable-the-ssh-manager)
after step 2. For an existing SSH login, see
[Connect over SSH](rooms.md#reach-a-computer-over-ssh).

1. **On the server**, use [Serve login](#sign-in-with-tailscale-serve) or
   make the loopback service at `127.0.0.1:4444` reachable
   through a private HTTPS reverse proxy on your trusted network. Forward
   WebSockets and preserve the original Host header. For a custom domain
   with Serve, use [the browser hostname](#use-a-private-browser-hostname).
   Without Serve, add the hostname to `server.allowed_hosts` and restart.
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
CLI may still need a login. For Claude Code, [check the default login or a
named profile in restricted mode](rooms.md#check-claude-code-sign-in) on
that computer as the connector user. Keep credentials out of the form and URL.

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

## Enable the SSH manager

This option is for a single trusted operator. Everyone with access to the
owner UI can add and forget computers. Protect the whole service, including
WebSockets, even behind a private proxy. The manager uses the local relay
directly and needs the host's OpenSSH client and `ssh-keygen`.

On a Mac running the updated server, run this once in the same checkout
as the same user. It installs or reloads only the `com.tether.ssh` user agent.

```sh
bash deploy/install.sh --ssh-only
```

Look for **Add computer** in **Machines** and
[pair your first computer](rooms.md#keep-a-computer-connected).
If the button still says **Connect a computer**, check `ssh.err.log`.
Use `bash deploy/uninstall.sh --ssh-only` to stop and remove just this
agent. Saved pairings resume the next time the manager starts.

To run the manager in the foreground on Mac or Linux, use
`uv run python -m cli.ssh_manager`. Run only one manager per relay.
It uses `127.0.0.1` and the configured server port. An explicit
`--url ws://127.0.0.1:4444/ws/terminal` can select a different local port.
Use the same server token and database path on both processes. The manager
reads the checkout's configuration and supports `TETHER_TOKEN`. If you set
`TETHER_DB`, use the same absolute path for both.

Protect the manager's private directory `~/.tether-ssh` (mode 0700,
overridable with `--state-dir`). It holds a separate key for each computer.
The manager creates a second credential beside the database, usually
`tether.db.pair-token` (mode 0600). The relay checks this file even when
the app token is blank. Keep both out of shared folders and logs.

## Check the connection

| What you see | What to check |
| --- | --- |
| The page loads but never connects | Forward WebSocket upgrades and preserve the original Host header. |
| A machine appears but a session is missing | Check the session name. Tether accepts letters A-Z and a-z, digits, dots, underscores and hyphens, up to 128 characters. |
| The desktop terminal shrinks | Zellij uses the smallest attached screen. On your phone, choose **Switch session** in Terminals or **Back to chat** in a room. |
| Chat says no routine is listening | Terminals work independently. For tasks, [choose a routine](../ROUTINE_PROTOCOL.md#what-answers-chat). |
