# Tether

**One room for your coding agents and live terminals.**

Ask `@Reviewer` to find a bug. Ask `@Tester` for a regression test.
Answer their questions from your phone and open the project's terminal
to run the test yourself.

Tether is a self-hosted workspace for one person. Each chat agent runs on a
computer you choose, in a folder you allow. Bring your own signed-in CLI.
You can also use terminals alone without an AI account.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/room-dark.png">
  <img alt="A Tether room with two agents discussing a checkout bug and its test" src="docs/room-light.png">
</picture>

## Try it on one Mac

Install [uv](https://docs.astral.sh/uv/) and [Zellij](https://zellij.dev/).
For chat agents, install and sign in to a current Codex CLI or Claude Code
on the same computer. From this checkout, start the server.

```sh
uv sync
uv run tether
```

In another terminal in this checkout, start a connector. Choose a trusted
project. This example uses the checkout itself.

```sh
uv run tether-term --machine studio --project app="$PWD"
```

1. Open [Tether locally](http://127.0.0.1:4444). Choose **New room**, select **Empty room** and name it.
2. Choose **Add agent → New chat agent** and call it `reader`. Select **studio**, check that **Working folder** shows **app**, and leave permission on **Read only**.
3. Send `@reader What does this project do? Read the README first.`
4. Add a second agent or continue the conversation. Each message goes to one agent. Recent room history goes with it.

Use **Needs input** to answer flagged agent questions and [opt-in Git
editor prompts](docs/needs-input.md). It shows which computers report
Git prompts even when the list is empty.
Use **View progress** during a run to watch the agent.

Choose [**Work**](docs/rooms.md#catch-up-on-room-work) to catch up on a room.
See your plan, the latest session statements and recent reported outcomes.
Open **Links** or **Outcomes** to check the messages they came from.

Use **More** in the top bar, then **Copy link**, to save the current page
or selection. This also works in the installed phone app. A [saved link](docs/rooms.md#links)
to a terminal previews the destination. Choose **Open** to connect.
Refreshing a running standalone terminal reconnects you to it. If you
refresh a pasted standalone link from the preview, it opens view only.

**New chat agent** suggests the room's first linked Zellij session.
On supported local connectors, choose a session for a dedicated progress
tab or use a temporary session per message. Send messages in the room.
The provider runs in the [configured workspace](docs/rooms.md#choose-an-agent)
on the selected machine.

Already working in Claude Code or Codex? With [owner authentication](docs/room-members.md#before-inviting-a-session),
choose **Add agent → From running session**. Pick the machine, Zellij
session and tab. For a verified conversation, check the room title and
choose **Attach session to room**. The connector sends one invitation
to the running app. If only the provider is detected, choose **Add & get
invite** and copy the join prompt into that conversation. Once it joins,
choose **Message** or address it by @name.

Click an agent's portrait to change its icon or color. **Open terminal**
on an agent card opens its saved tab. For managed agents, dedicated
progress tabs are view only.

To start a room instead, choose **New room → Running session**, check the
suggested title and select **Create room and attach session**. From a verified
terminal, [**Join room**](docs/rooms.md#join-room-from-a-running-session)
opens review directly. The session keeps its model, history and permissions.

For a view-only Zellij shortcut without chat, choose **Terminal only**
in **New room** or **Add agent**. A saved terminal agent reserves that tab
across rooms. To invite it to chat, choose **Join room** on its card.
You can also [open a saved room from Terminals](docs/rooms.md#open-a-room-from-terminals).
Choose **Enable typing** to interact with the process and **Back to chat**
to leave it running. Room messages never go to a terminal.

In **Terminals**, choose a computer in the sidebar or above **Sessions**
on a phone. With a terminal open, the sidebar shows the current session
and its computer. Choose ☆ to star it, or filter **Other live sessions**
by session or computer. Use **Recent** in the heading to jump back or
**Switch session** to browse the full list.

Choose [**Tabs**](docs/rooms.md#switch-zellij-tabs) in an open terminal,
even in full screen or with Zellij's tab bar hidden. Filter the list and
tap a numbered row. **Tabs** stays available to switch again or **Show full
session** for split panes and native controls. Each browser tab can return
to its own verified selection in each session.

Choose [**Tabs** then **New tab**](docs/rooms.md#start-a-shell-tab) to
open a shell in that session and keep your typing choice. On a direct
connector, add `--allow-new-tabs` for tabs only. The existing
`--allow-new-terminals` option allows both tabs and new sessions.

Use **Enable typing** at the left of the terminal toolbar. Choose **Typing
on** to turn it off. Either choice stays with this session in this browser
tab across Zellij tab switches, app changes, reconnects and reloads. Tether
checks the session before restoring typing. If a terminal opens without
output, typing pauses after eight seconds. Choose **Reconnect** in the
terminal to keep your unsent line. Check the prompt before retyping.
Text already sent may still be there.

**Start with typing on** sets the default for running sessions you open,
including from a link. Checking it in **More** also enables typing in the
current verified session. Room tabs still open view only.
[Copy text, paste and open links](docs/rooms.md#copy-text-paste-and-open-links)
from a terminal on your phone or desktop.

To [share PDFs, screenshots or other files](docs/photos.md), choose **Files**
in the top bar or the photo icon in a live terminal, including one in a room.
Pick, paste or drop up to six files, up to 25 MiB each. Review the selection
and destination, then choose **Share**. Copy the saved paths on that computer,
including over SSH. Sharing works in view only and sends no keys. If the
picker says **Photos only**, update the connector and any SSH bridge.

Use **Attach** in a [room note](docs/rooms.md#add-files-to-a-note) to keep
files for people signed in to Tether. In legacy Chat, use the paperclip and
choose **Send** when you want the attachments to reach a routine.

Picked the wrong project? Remove the agent and add it again with the
right folder. Its earlier messages stay in the room. [Managing rooms](docs/rooms.md#manage-a-room)
explains what happens when you delete a conversation.

You can also [create a room from Codex CLI, Claude Code or your shell](docs/mcp.md).
To let a client read messages and agent names, choose the rooms it may
see with [TETHER_MCP_ROOMS](docs/mcp.md#let-a-client-read-rooms).

Choose **System**, **Light** or **Dark** next to the Tether logo.
On a phone, open the navigation menu first.

## Add another computer

For automatic reconnection, [enable the SSH manager](docs/setup.md#enable-the-ssh-manager)
once on the Tether host. In **Machines** or **Terminals**, choose
**Add computer → Keep connected**. Enter an address the host can reach.
Run the copied command on the other Mac or Linux computer with OpenSSH,
uv and Zellij. Copy its `tether1` line before closing that terminal, paste
it back into Tether and choose **Connect**. See [pairing and removal](docs/rooms.md#keep-a-computer-connected).

For a temporary connection, install uv and Zellij on the other computer.
Choose **Connect a computer → Directly** (or **Add computer → Direct**
with the manager enabled). Enter a name, choose **Show command**
and copy the **Install and connect** command. Run it in any folder on the
other computer. It installs `tether-term` from
GitHub for your account and starts only the connector. Leave it running.
Choose **Reconnect** if `tether-term` is already on PATH.

Terminal agents need no project. For chat agents, select **Enable coding agents** and
list the folders you trust. See [SSH setup](docs/rooms.md#reach-a-computer-over-ssh)
and [private phone access](docs/setup.md).

**Protect every route with a private network or authenticated HTTPS proxy.**
With [Tailscale Serve login](docs/setup.md#sign-in-with-tailscale-serve),
you can restrict Tether to specific Tailscale accounts on your devices.
You can also [keep a private HTTPS hostname](docs/setup.md#use-a-private-browser-hostname)
in your browser and copied links while Serve checks the device account.
Anyone with access can type as you and request agent edits. Project aliases
choose a working directory. They do not isolate an operating system account.

## Upgrading

The default server disables Chat, Taps and routine execution. It preserves
history and queued tasks. [Review the migration guide](docs/terminal-migration.md)
before opting back in. The legacy shell routine can execute message text as
commands, including messages queued while it was offline.

[Setup and troubleshooting](docs/setup.md) · [Architecture](specs.md) ·
[Routine protocol](ROUTINE_PROTOCOL.md) · [Technology choices](docs/tech-stack.md)
