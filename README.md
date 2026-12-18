# Tether

**Your Zellij sessions, in any browser.**

You leave a build running at your desk. On your phone, open the same terminal,
read the output and answer a prompt. Close the tab and pick up where you left
off at your desk.

Tether is a self-hosted web app. It lists sessions from computers you connect
and opens them **view-only** until you enable **Type**. It works with whatever
is already running in Zellij.

```mermaid
flowchart LR
    D["Desk computer<br/>build · docs"] -->|"connector"| T["Tether<br/>private server"]
    L["Laptop<br/>tests"] -->|"connector"| T
    P["Phone browser"] -->|"open build"| T
    style D fill:#185646,stroke:#57b89c,color:#ffffff
    style L fill:#185646,stroke:#57b89c,color:#ffffff
    style T fill:#174387,stroke:#74acff,color:#ffffff
    style P fill:#443780,stroke:#b3a6ff,color:#ffffff
```

Start with one computer. The server and connector can run side by side.
You can leave Chat and Taps unused. The optional macOS installer enables
shell commands through Chat, so use the steps below for terminal access alone.

## Open your first session

From a checkout on a Mac with [uv](https://docs.astral.sh/uv/) and
[Zellij](https://zellij.dev/) installed, start the server.

```sh
uv sync
uv run tether
```

In a second terminal in the same checkout, start the connector.

```sh
uv run tether-term --machine studio
```

Open [Tether locally](http://127.0.0.1:4444), open the sidebar and select
**Terminals**. Pick a session under **studio**. If the list is empty, run `zellij --session demo`
in another terminal as the same user. Leave it running and look for **demo**.

Sessions open view-only. **Type** enables keyboard input, including the phone
keys for Esc, Tab, Ctrl-C and arrows. Zellij sizes the session to its smallest
attached screen, so your desktop may shrink until you detach. Opening an
exited session can bring it back.

Keep both processes running. The “No routine listening” notice applies only to Chat.

## Connect a phone and a second computer

Use one server. Each additional computer connects **out** to that server.
There is no SSH login form in the browser.

1. **On the server**, make the loopback service at `127.0.0.1:4444` reachable
   through a private HTTPS reverse proxy on your trusted network. Forward
   WebSockets and preserve the original Host header. For a custom domain, copy
   [config.example.yaml](config.example.yaml) to `config.yaml` if needed,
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
installer on the second machine would start another server and a shell routine.

## Keep access private

Treat access as control of your account. Restrict the whole service to trusted
devices and users. Keep it off the public internet. An empty token or
`change-me` disables token checks. A real `server.auth_token` protects WebSockets
and selected HTTP endpoints. History and attachments still require network
protection. Tether has no individual user accounts.

The server stores chat history in SQLite and uploaded files on disk. Terminal
output passes through the relay without being saved in chat. Browser speech
services and external routines can send data to their own providers.

## Why does the app open on Chats?

The current interface opens on **Chats**. Select **Terminals** in the sidebar
(on a phone, tap ☰ first). **New chat** creates a message thread. It cannot
connect a computer or start a Zellij session by itself.

**Warning.** When the shell routine is listening, it executes message text as
commands under your account. Even a question can produce `command not found`.
**Taps** send saved commands through that same channel. Check **More → Status
page** before sending anything. See [what answers Chat](ROUTINE_PROTOCOL.md#what-answers-chat)
for the optional routines and their limits.

## Run in the background on macOS

Only use the installer if you want the **shell routine**. It replaces matching
foreground processes and installs launchd user agents for the server, shell
routine and, when Zellij is on PATH, the local terminal connector.

```sh
bash deploy/install.sh
scripts/tetherctl status
scripts/tetherctl logs term
scripts/tetherctl --help
```

Remove the agents with `bash deploy/uninstall.sh`. For terminal access alone,
use the two foreground commands above.

[Architecture](specs.md) · [Routine protocol](ROUTINE_PROTOCOL.md) ·
[Technology choices](docs/tech-stack.md) · [Development milestones](task-sequence.md)
