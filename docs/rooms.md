# Rooms and SSH

A room can have **chat agents** that answer messages, **terminal agents**
that open an existing Zellij tab, and [running sessions](#join-room-from-a-running-session)
that join chat. A connector starts a coding CLI only for a managed chat
agent's turn. Use a separate room for each
trust boundary. Providers can receive recent messages from other agents
in the same room, even across machines.

## Connect a computer

Choose **Connect a computer** in **Machines** or **Terminals**. With the
[SSH manager](setup.md#enable-the-ssh-manager) enabled, the button says
**Add computer** and **Keep connected** is selected. All commands are built
in the browser. The direct and manual forms stay local. Pairing sends the
name, address, port, project and profile names, permission choices and
public pairing result. Full folder and profile paths stay in the command.

| | Start the connection on | Choose it when |
| --- | --- | --- |
| [Keep connected](#keep-a-computer-connected) | The computer with your Zellij sessions | You want Tether to reconnect automatically over SSH |
| **Directly** or **Direct** | The computer with your Zellij sessions | You can leave a connector running there |
| **Connect over SSH** or **Manual SSH** | The Tether server | You have a verified SSH login and can leave a bridge running |

Install uv and Zellij on the computer with the sessions. For **Directly**,
choose **Show command → Install and connect → Copy command**. Paste it in
a terminal in any folder on that computer. It checks Zellij, installs
`tether-term` for your account from a pinned Tether download on GitHub,
and starts only the connector. No checkout is needed. Leave it running.
Choose [Reconnect](setup.md#reconnect-without-installing) for an existing
installation or a prepared local checkout.

The command uses the address you opened Tether at. If you use a
[custom browser hostname](setup.md#use-a-private-browser-hostname),
commands and invitations use the Tailscale Serve address. For another computer,
use a private network address. A loopback address such as `127.0.0.1` only
works on the server itself, including the [SSH bridge](#reach-a-computer-over-ssh).
Enter any proxy login at the terminal prompt. If required, set `TETHER_TOKEN`
privately in the terminal that starts the connection.

Terminal access needs no project or coding CLI. Existing sessions open view
only by default. **Allow new terminals from Tether** and **Enable coding agents** are
separate options, both off at first. The first allows new sessions and
[shell tabs](#start-a-shell-tab). Both options turn off again if you switch
the connection or the SSH host.

For agents, list each folder by its full path. Tether suggests a label from
the folder name, and you can change it. The label appears as the workspace
under **Working folder** when you add an agent. The path sets the agent’s working folder.
It does not limit terminals or isolate the agent.
To change folders or profiles later, restart a temporary connector with a
new command, or forget a paired computer and pair it again.

## Keep a computer connected

Enable the [SSH manager](setup.md#enable-the-ssh-manager) once on the Tether
host. On the other Mac or Linux computer, enable Remote Login or start
`sshd` with public key login and an Ed25519 host key. Install uv and Zellij.
You need access to GitHub for setup. The computer needs no Tether token,
proxy login or checkout.

1. In **Machines** or **Terminals**, choose **Add computer → Keep connected**.
   Enter a host name or IP reachable from the Tether host, such as a VPN
   name. Omit the login and port. Check the suggested name. Use **Advanced**
   for an SSH port other than 22. Select only the permissions you need.
2. Choose **Show command → Copy command**. Run it once on the other computer
   as the user who owns the sessions, without sudo. Copy the line starting
   with `tether1` before closing that terminal. If the SSH server keeps its
   public host key elsewhere, append `--host-key-file /absolute/path/to/host_ed25519.pub`
   to the command. Use the server's public key file, never a private key.
3. Paste the line directly from that computer and choose **Connect**. This
   trusts the account and SSH host key in the line. Check the source before
   trusting it. **Online** requires a matching connector and session report.

The command installs a pinned copy of Tether under `~/.tether-pair-ID`.
It saves the Zellij executable, PATH, provider choices and any private
paths on that computer. A dedicated public key in `~/.ssh/authorized_keys`
can start only this connector. The connector can still let someone type
into existing terminals as that user. Keep access to Tether private.

**Machines** keeps up to 32 saved computers, including unfinished setups.
Choose **Finish setup** to paste a result later. To see the command again,
enter the same settings in **Add computer**. A repeated grant must match.
Offline computers retry independently. Check the VPN, SSH port and account
if one stays offline. If the host key changes, Tether blocks the connection.
Verify the change on that computer before pairing again.

**Forget** stops automatic connections and deletes the dedicated key on
the Tether host. It may interrupt a running agent and will detach terminals.
Copy the removal command in the dialog and run it as the same user on the
other computer to remove its grant and private setup file. If the tool is
gone, remove only the line ending in the exact `tether-pair-ID` marker
shown in the dialog from `~/.ssh/authorized_keys`. Revoking a key alone
does not close an existing SSH connection.

## Connect a project

Run the connector as the user who can run Zellij and the signed-in CLI.
Use the same Tether version on both sides. Omit all project flags for
terminal access alone. The direct examples here assume `tether-term` is on
PATH and the server is local. For a different server, keep the `--url`
from the guide.

```sh
tether-term --machine studio --project api=/work/api --project site=/work/site
```

**Machines** lists installed providers and project aliases. Discovery
checks for supported CLI flags, so check login and model availability on the host
if a turn fails. Use current Codex CLI with sandboxed exec or Claude Code
with restricted mode. Custom shell wrappers are skipped. Set
`TETHER_PROVIDERS=codex` or `TETHER_PROVIDERS=claude` on the connector
to offer only that provider. Codex runs without user config and custom
exec policy rules to avoid inheriting local integrations and grants.

With **Enable coding agents** on, follow the sign-in steps for your CLI.
For Claude Code, [check the login in restricted mode](#check-claude-code-sign-in).
Manual SSH uses the remote account’s non-interactive PATH. Pairing saves
the setup PATH and honors provider restrictions both at setup and at login.
If the owner wants both tools,
they can add the missing name to the list (`codex,claude`) and restart the
connector. The guide leaves that setting alone.

- **Direct on a Mac started by launchd.** Set `TETHER_PROVIDERS` under
  `EnvironmentVariables` in `~/Library/LaunchAgents/com.tether.term.plist`.
  In the checkout, run `scripts/tetherctl stop term` and then
  `scripts/tetherctl start term`. `restart` does not read the changed file.
  `reload` and `deploy/install.sh` write the file again without your change.
- **Paired.** A tool must be on the list saved at pairing and on the list the
  remote account uses for SSH commands, if it sets one. Restarting the SSH
  manager picks up a change to the account's list and briefly disconnects
  every paired computer. It never changes the saved list or PATH. For those,
  wait until the computer is idle, choose **Forget**, run the removal command
  there and pair again from a terminal with the right setting.

When a computer cannot offer Codex or Claude Code, its card and **Machines**
say whether it is turned off, not found, not supported or not confirmed. Open
the steps below that status, such as **How to enable Claude Code on studio**.
Only the person who runs that connector can make the change. Anyone else can
choose **Use** next to another computer that offers it.

### Check Claude Code sign-in

Open a terminal on the agent’s computer as the user who runs `tether-term`.
For SSH, use the remote SSH account. Tether runs Claude Code in restricted
mode. A regular check can say you’re signed in because it sees a shell token
that restricted mode ignores.

- **Default sign-in.** Run `claude --restricted auth status`. If signed out,
  run `claude --restricted auth login`.
- **Named profile.** Go to that profile’s configuration directory on the
  same computer. Run `CLAUDE_CONFIG_DIR="$PWD" claude --restricted auth status`.
  If signed out, run `CLAUDE_CONFIG_DIR="$PWD" claude --restricted auth login`
  from that same directory.

If a turn reports a Claude Code sign-in error, open **Agents** in the room
to see the steps for that agent. Check the status again after signing in,
then resend your message. Keep credentials out of Tether.

**Add Claude profile** gives a public name to a private configuration
directory. Use native Claude Code and an existing directory separate from
the project. The connector rejects symbolic links. The guide adds one
`--claude-profile 'NAME=/absolute/path'` per profile to `tether-term`,
`tether-ssh` or `tether-pair grant`. Keep the command private. The connector
reports only the names. Omit the flags for the default sign-in.

## Reach a computer over SSH

**On the remote computer**, install uv and Zellij as the user who owns
the sessions. In **Connect over SSH**, choose **Copy install command**
and run it there once in any folder. Skip this step if `tether-term` is
already installed. Install and sign in to a coding CLI there if you want agents.

**On the Tether server**, configure key-based login and any nonstandard
port in OpenSSH. Log in once and verify the host key. After logging out,
check that SSH finds both programs. Replace `office` with your host.

```sh
ssh office 'command -v zellij && command -v tether-term'
```

- **Two paths** means you can start the bridge.
- **One path** means SSH cannot find `tether-term`. Open **Advanced** and
  choose **Copy path command**. Run `printf '%s\n' "$(uv tool dir --bin)/tether-term"`
  on the remote computer after the uv tool install. Paste the printed path
  into **Advanced** and leave it open. For an existing checkout, use the
  absolute path to its `.venv/bin/tether-term` instead.
- **No paths** means SSH cannot find Zellij. Check that the remote account
  has Zellij on PATH for non-interactive SSH commands and try again.

Choose **Show command**. Start the bridge in the Tether checkout on the
server and leave it running. Here is an example with a remote path.

```sh
uv run tether-ssh user@host --machine lab --project api=/work/api \
  --remote-bin /home/user/.local/bin/tether-term
```

Omit the last option if tether-term is on the remote PATH. The bridge
uses strict host checking, disables agent and port forwarding, and
authenticates to Tether locally. The remote connector uses standard
input and output. Keep shell startup messages off standard output.

## Switch sessions and start typing

In **Terminals**, choose a computer in the sidebar. On a phone, swipe
across the computers above **Sessions**. Each count shows how many
sessions that computer reported. Choose ↗ beside the computer to see its
details in **Machines**. This browser remembers your choice. Use the arrows
to page through eight sessions at a time.

In **Sessions**, open a session or choose ☆ beside it to keep it in the
sidebar. Check the computer name under each entry, especially if you use the
same session name on two computers.

Search checks every computer, session and Zellij tab, including tabs outside
the preview. Each word must match. Results show the computer alongside
the session name. Choose ☆ to list a session first. **Starred only** includes
all computers. The star stays on this browser if the session goes offline,
until you choose **Forget**. **Clear filters** returns to one computer.

The sidebar lists only the sessions you starred, in the order you added
them, under the computer list. It never suggests other sessions. A starred
session that is offline or not running stays in its place and says why.
Forget it from **Starred only** in **Sessions**, or choose ☆ again when it is
running. With nothing starred, the sidebar says so.

With a terminal open, the heading names the current session and has its ☆. On
a phone, the ☆ is in **More**. Open the navigation menu to reach your starred
sessions and the computers. Choosing a computer leaves the session running
and lists that computer's sessions.

**Switch session** and the sidebar's **All sessions** leave the session
running and return to the top of **Sessions** with the search and
**Starred only** filters cleared.

The heading shows the selected session and computer. A check mark appears
when the terminal connects and disappears if the connection closes.
The heading stays in place while you scroll through **Recent**, even in
full screen.

**Recent** lists the last six sessions you successfully opened here, newest
first. It skips the session on screen, unavailable sessions and agent
progress and includes starred sessions. It sits above the session search,
and in the heading while a terminal is open. On a phone, you can swipe across
it. With a keyboard, use the arrows, Home or End, then
Enter or Space. Switching this way keeps full screen.

On Zellij **0.43.1**, **0.46.1** and **0.46.2**, each browser tab remembers
where you were in each session while its connector keeps running. Select
a Zellij tab with a click or the keyboard. Switch apps, change sessions or
reconnect and you can pick up there. Refreshing the page or choosing
**Reload the app** returns you to the same running session and Zellij tab.
A hidden page waits until you bring it back. Switching away from that
session cancels the return.

When you switch browser tabs or apps, typing pauses immediately. Once a
standalone terminal has shown output, Tether keeps it connected for up to
15 minutes on desktop or 5 seconds on a phone or tablet. Output continues
on the same screen. After that, Tether releases the terminal size and
checks the saved destination when you return. If the connector cannot
verify the previous tab, open the session again and choose a tab.

If tab IDs temporarily disappear, Tether pauses input and waits for the
same verified tab. If the tab closed or changed, choose another in **Tabs**.
A connector restart clears its saved whole-session focus.

Typing starts off. The button on the left of the terminal toolbar shows the
state on phones and desktops:

- **Typing off** (neutral): select it to type.
- **Typing on** (green): select it to stop.
- **Typing paused** (dashed outline): Tether is hidden, reconnecting or still
  verifying the terminal. Input is blocked. Typing resumes by itself once the
  same terminal is verified. Select the button to keep it off instead.

Your choice belongs to one terminal: the computer, the running session and,
when one is selected, the Zellij tab. It comes back when you return after
switching apps, sessions or views, after a brief disconnect or a refresh, in
Terminals and in a room. Turning typing off also stops **Start with typing
on** from turning it back on for that session. Other sessions and other tabs
get nothing from the choice. A new browser tab starts without it, and Tether
forgets an "on" choice when it sees the session or tab end or change. A
session without a verified ID that is replaced while this browser is
disconnected cannot be told apart from the old one.

On a short phone screen, **Recent** gives way to the terminal. **Tabs** and
**Full screen** stay visible. Find **Switch session** and photo and chat
actions in **More**. A phone waits for a tap to show its keyboard.

While reconnecting, typing pauses and the phone's unsent line stays read
only. Check the live prompt before retyping anything you sent. Text may
already have arrived, and Tether never sends it again. Refreshing the page
or switching sessions or Zellij tabs clears unsent text.

If the terminal fails to open or shows **No output yet** after eight
seconds, choose **Reconnect** in the terminal. You can also wait for the
first output if you expect the program to be quiet. Reconnect checks the
same session and tab again. A terminal opened from a room restores only
the choice you made for that tab. Once output arrives, a quiet prompt can stay open indefinitely.

Check **Start with typing on** in **Sessions** to type when you choose a
running session or create a new one on this browser. Checking it in **More**
also enables typing now in the running session you opened in **Terminals**.
Room tabs do not use this setting. Git prompt inspections, resumed sessions
and sessions opened to share a photo start view only. Agent progress stays read only.

### Switch Zellij tabs

In a running standalone terminal, tap **Tabs** beside **Full screen**.
It works with Zellij's tab bar hidden and stays available in full screen.
Scroll the numbered rows or filter by title or number. Tap a row to open
that tab. The numbers show the order in the list. Tether uses a verified
ID to open the exact tab, even when two titles match.

Open **Tabs** again to see **Current** and switch to another tab. Choose
**Show full session** for split panes and native Zellij controls. This
clears the tab choice for that session. Switching keeps full screen and
your current typing choice. The new view waits for confirmation before
enabling input. Unsent text is cleared when you switch. Closing the list
without switching keeps the draft.

The picker can show up to 200 tabs. A disabled row can say **Held**,
**Exited**, **Floating pane**, **Split panes** or **Synchronized** when
Zellij reports that condition. Otherwise it says **Unavailable**. Choose
**Show full session**, or close **Tabs** if you're already there, to use
Zellij's own controls.

If you see titles alone, update the connector on the session computer and
any SSH bridge, then reconnect. Check for Zellij 0.43.1, 0.46.1 or 0.46.2
and a single live terminal pane in each tab. On 0.43.1, switching with
other viewers also requires proof of independent focus. Older connectors
can open the unique titles they already verify. Room views stay on their
pinned tab.

### Read recent terminal output

On a phone, drag down on the terminal to read earlier lines with typing
off. This works in a full session, an individual tab and a pinned room tab.
Swipe up to the bottom or tap **Back to live** to see the latest output.
While **History** is open, the text stays still as new output arrives.
You can select text or press **Copy / Links**. Terminal input
pauses and your unsent line stays in place.

The browser keeps up to 2,000 rows of plain text in memory from the
current view. It can only show output it saw while connected. Switching
views, leaving the page or reconnecting clears this history. A program
that repaints the screen can change several lines between updates.

In a full session with **Typing on** and mouse reporting, a swipe still
scrolls the pane in Zellij. Turn typing off to read locally. Individual and
room tabs always scroll locally. To use Zellij's own history from an
individual tab, save any unsent text before choosing **Tabs**, then
**Show full session**.

### Start a shell tab

In a running standalone terminal, choose **Tabs** then **New tab**.
This works in full screen and from a tab you already selected. The
connector asks Zellij for one tab with its default shell in the current
session. Look for a title like `Shell a12bc34de567`. Tether opens that
exact tab after verification and keeps full screen and your typing choice.
If you close the picker or move on, you can select the new tab later.

Creation is off by default. For tabs only, start the direct connector
on the session computer with this option.

```sh
tether-term --machine studio --allow-new-tabs
```

[Allowing new terminals](#start-a-new-terminal) also allows shell tabs.
Over SSH, the bridge and the remote connector must both support tab
creation and allow new terminals. A paired computer uses its saved grant.
Anyone with access to Tether can start a shell where you enable creation.
Rooms and agent progress views never offer **New tab**.

If **New tab** is disabled, check the connector permissions, supported
Zellij version and tab list. At 200 tabs, close one in Zellij first.
If creation is **not confirmed**, check **Tabs** or the original computer
before trying again. A shell may already be running. Tether never repeats
a creation request automatically.

## Copy text, paste and open links

In a terminal or room tab, drag over the text and press Cmd+C, Ctrl+Shift+C
or Ctrl+C. This works in Zellij and in view only. With nothing selected,
Cmd+C and Ctrl+Shift+C do nothing. Ctrl+C still interrupts the running
program when typing is on.

Press **Copy / Links** in the terminal bar (**Copy** on a phone). It works in
Terminals, in a room terminal and in full screen.

- **Links** lists the web addresses, newest first. **Copy** copies one. Press
  the address itself to open it in a new tab. Addresses with a login in them,
  and anything that is not HTTP or HTTPS, are left out.
- **Lines** lists the text, newest first, with indentation kept. Tap a line to
  copy it.
- **Select text** shows the screen in a box, so you can copy all or part.

If you highlight text first, the panel opens with that text alone. If the
browser blocks copying, the value is selected for your device's own Copy
command.

The panel says what it covers. It reads the current screen, plus scrollback
or the history this page has on screen where there is some. While you read
paused history on a phone, it lists that history and not the live screen
behind it. In a tab chosen through **Tabs** or pinned to a room, the panel
names the tab and can list links remembered from it (up to 50 for each of 16
tabs). Links are remembered only when you open the panel there and when you
leave the tab, so output that scrolled away in between can be missed. Nothing
watches in the background. In a full session, Zellij can change tabs without
Tether knowing, so nothing is remembered and history may include another tab.
Everything is read in your browser and forgotten when you reload.

Zellij often draws a long address as separate rows. Where an address runs to
the edge of its pane, the panel also offers a **Possible wrapped link**. It is
a guess, so it can only be copied. Check it before using it.

Click or tap an HTTP or HTTPS link in the terminal to open it in a new tab.
Drag over a link to select its text without opening it. Check the destination
before opening links from unfamiliar output. If the new tab hides Tether,
returning can reopen the same session. Unsent text can stay in the phone's
input box, but nothing is sent. Switching sessions clears that box.

With typing on, paste into the terminal or choose **More**, then **Paste text**.
If the browser cannot read the clipboard, paste into the preview yourself.
Check the session and computer, edit the text and choose **Send text**.
Line breaks and tabs become spaces, and other control characters are dropped.
Press Enter separately in the terminal. Switching sessions or losing the
connection discards the preview.

## Start a new terminal

**New terminal** in Terminals starts a separate Zellij session
on a computer you pick. If the computer you chose allows new sessions,
the dialog preselects it. Check the destination before choosing **Create
terminal**. It needs no coding agent. It is off by default. Turn
it on where the connector starts, for a direct connector or for the SSH bridge.
Under **Machines**, **Allow new terminals from Tether** adds the option for
you. This also lets you [start a shell tab](#start-a-shell-tab) in an
existing session.

```sh
tether-term --machine studio --allow-new-terminals
uv run tether-ssh user@host --machine lab --allow-new-terminals
```

Both sides of an SSH connection need a version with this option. To turn it
off, restart a temporary connector without it, or forget and pair again.
Anyone who can open your Tether can then start a shell as the connector user,
so keep the service private. Connectors without the option still open their
existing sessions.

- The connector picks a name such as `term-3f9a0c12` and runs a fixed Zellij command. The session uses that computer's own Zellij settings and default shell, and starts in the home folder. Tether sends no command, path, name or text.
- The terminal opens once the connector confirms it. **Start with typing on** applies only in Terminals. You can [open a room from the session](#open-a-room-from-terminals). Nothing you write in the room is typed into it.
- If you close the dialog or move on before the answer arrives, a notice offers to open the terminal instead of replacing what you are looking at.
- If the answer is lost, the terminal is **not confirmed** and may exist. Tether never tries again by itself. Check the session list first.
- Each computer creates one terminal at a time and allows 16 running terminals started this way. Renamed sessions still count. You can close a shell on the computer or by typing `exit`.
- Tether settings, its token, and proxy addresses that contain a login are left out of the terminal's environment. Other variables of the connector process are inherited.

## Rename or end a terminal session

**End session** stops all tabs and running commands in that Zellij session
for everyone. Unsaved work can be lost. To stop viewing and leave it running,
choose **Switch session** in Terminals or **Back to chat** in a room.
Removing a terminal agent or shortcut also leaves the session running.

Under **Machines**, choose **Connect a computer** or **Add computer**, then **Allow new terminals
from Tether** and **Allow renaming and ending new sessions**. Both start off.
Run the command on the computer with Zellij or, for manual SSH, on the
Tether server. Anyone with access to your Tether can then request
these changes. Keep it private.

```sh
tether-term --machine studio --allow-new-terminals --allow-manage-terminals
uv run tether-ssh user@host --machine lab --allow-new-terminals --allow-manage-terminals
```

Only live sessions created through **New terminal** during this connector
connection qualify, and only while the connector can verify them. Existing
sessions, agent progress and exited sessions do not qualify. **More** explains
when the actions are unavailable. Check that the server and connector are up
to date, including both ends of an SSH connection. The list must be complete
and contain at most 200 sessions.

Open the session in **Terminals**.
Choose **More** and check both the session and the computer.

- Choose **Rename session** to change the name while commands continue.
  Check the new name before confirming. Start with a letter and use up to 32 letters
  (A-Z, a-z), digits, hyphens or underscores. Avoid the prefixes `room-` and
  `term-` and the names `help`, `options` and `web_server_bus`. Choose a name
  unused on this computer, including exited sessions and offline room
  shortcuts. Changing only the case does not count.
- Before choosing **End session**, check with other viewers and save your
  work. Type the current session name exactly and choose **End session**.
  With a keyboard, tab to the button and press Space. Enter cannot end the
  session. There is no undo.

Both changes disconnect viewers and turn typing off. Older links that
store only the session name can be cleared even if the change fails.
A saved tab stays on its agent. If it becomes unavailable, choose **Change
tab** or **Change pin** after checking the new name.

If the result is **not confirmed**, the change may have happened. Check
Zellij on the computer and refresh the list before doing anything else.
Tether never retries automatically. A connector disconnect ends management
of these sessions and can clear their shortcuts. They keep running. Restart
without `--allow-manage-terminals` to leave only creation enabled.

## Open a room from Terminals

Use the button beside a running session or in its viewer. Tether checks
the computer and session together. If you chose a specific tab in the
viewer, **Open room**, **Create room** and **Join room** use only that tab.
Return to the session list to see rooms for other tabs.

- **Open room** takes you straight to chat, even if several agents have tabs in this session.
- **Choose room** lists each matching open room once. Select a room to open its chat. Closed and archived rooms stay in history.
- **Create room** opens review when Tether can identify the running conversation. For an ordinary terminal it saves the verified tab and opens it view only. If several tabs are available, choose one first.
- **Join room** lets a verified conversation join its saved room or opens review for a new one. After it joins, use **Message**.
- **Room help** explains why the session has no [verified tab](#when-a-tab-is-unavailable). A name in the session preview alone cannot identify a tab.

You can also reach chat from the room's original session or an old shared
link. To view a saved tab, choose [**Open terminal**](#view-terminals-in-a-room)
on its agent card. A changed tab stays unavailable until you check and update it.

## Create a room

Choose **New room**. With [owner authentication](room-members.md#before-inviting-a-session)
the first choice is **Running session**. Search by conversation name,
folder, computer, terminal, tab or displayed session ID. Filter by **Zellij session** or machine
or choose **Refresh** to check the latest reports. The list hides current
invitations, joined sessions and tabs already saved as terminal agents in
any room. To invite a saved tab, choose **Join room** on its terminal card.

Select **Choose session** and check the details. You can edit the suggested
room title or **Choose another session**. Selecting **Create room and attach
session** saves the room and invites that conversation. [Check its join
status](#join-room-from-a-running-session) before sending a message. If the
target changes, choose it again. A similar name or folder cannot replace it.

Other starting points are available in the same dialog.

- **Empty room** needs only a title and no machine. Add agents whenever you are ready.
- **Room with an agent** suggests a title from the workspace and agent name. Once you type your own title, changing the workspace or agent leaves it alone.
- **New task** starts with what needs to be done, and can keep a source link.
- **Research** starts with a question you want to answer.
- **Terminal only** saves a live tab for viewing without inviting it to chat.

**New task** and **Research** have three steps. Enter the work, optionally add a
chat agent, then review the choices.
Older servers only show the choices they support.

For **Terminal only**, choose a session to see its tabs and filter by tab name.
With **All sessions**, you can also search by session or computer. Check
the destination and tap a tab to select it. With a keyboard, move through
the list with the arrow keys, then press Enter or Space. Escape clears a
search first. The form suggests the tab name as the room title, or the
session name for a label like `Tab #1`. Edit the suggested room title and
shortcut name as needed. This path needs no project, provider or model.

Tether saves the room and its first agent together. If the connector no
longer lists the selection, the form keeps your choices so you can correct
them. Saving starts no provider turn and sends no terminal input.

### Plan first, then allow edits

Any starting point works for this. You decide each step, and nothing moves on
by itself.

1. Add one agent and leave **Permission** at **Read only**.
2. Ask that agent for a plan, for example `@builder Read the checkout code and propose a plan. Do not change files.` For a task or a question, **Work**, then **Put in draft**, fills in what you saved. Check it and send it.
3. Read the plan and continue the conversation until you agree. Every message is a new turn, still read only. **Edit details** is the place to keep the agreed plan under **Now** and **Next**.
4. When the agent is ready, open **More** on its card and choose **Allow edits**. Check the agent, project and computer, then confirm. This sends nothing.
5. Send the next message, for example `@builder Go ahead with the plan.` The agent can change files in that project from this turn on.
6. Choose **Make read only** when the work is done.

Agreeing with a plan in a message does not allow edits. Only **Allow edits**
does. Other agents keep their own permission. If a server does not offer the
button, add another agent and choose the permission in its form.

## Join room from a running session

To add a conversation to the room you're reading, use [owner authentication](room-members.md#before-inviting-a-session)
and choose **Add agent → From running session**. On a phone, open **Agents**
first. **Zellij session** starts with the session and computer of the first
agent with a saved tab. Choose **Machine** first to limit **Zellij session**
to that computer. **All sessions** keeps that machine selected and includes
verified conversations without tabs. Use **All machines** to search across
computers. An offline selection stays selected until you change it.

Pick a Zellij session to see its tabs in order. Each tab shows its running
app or explains why it cannot be invited. A reserved tab cannot be used
again. If only the app is detected, **Add & get invite** saves the exact
tab and opens **Join room** with the name and app filled in. Create the
invitation and paste the prompt into that running conversation. The
session needs to join before you can message it.

Search by name, folder, machine, terminal, tab or session ID. For a verified
conversation, use **Choose tab** or **Choose session** and check the provider,
machine, session ID and room title.
**Choose another session** returns to your search without sending anything.

Choose **Attach session to room** once. You stay in chat with the same room
and history. The session can read messages posted after the invitation.
Its provider can see what it reads. For a verified tab, Tether saves a
terminal shortcut without opening it. The session and new shortcut use
the tab name, with unsupported characters replaced by hyphens and a number
added if needed. A thread without a usable tab name uses the provider name.

For a saved shortcut, choose **Join room** on its terminal card to invite
that session without adding another agent or renaming the shortcut.
In **Terminals**, choose **Join room** beside the session or in its viewer.
If several rooms or tabs match, choose one.

**All sessions** hides conversations invited to or joined in another room.
A specific Zellij session shows their tabs as **Already in a room**. In this room, choose **Join status** to check a pending
or failed invitation, **Compare code** to confirm a match or **Message**
to write to a joined session. Revoking an invitation leaves its terminal
shortcut in place. To invite that tab again, use **Join room** on the card.

An updated connector recognizes interactive Claude Code sessions with a
local peer socket and a verified single-pane Zellij tab. It can also offer
active CLI threads loaded by the local Codex app server. Choose those from
**New room** or **Add agent → From running session**. A thread with no
verified terminal requires code comparison and never gains a tab shortcut.
Both providers keep the current conversation, model and permissions. The
connector never resumes the conversation or sends keys. No new project
grant, agent process, invitation download or MCP setup is needed.

The connector sends a single invitation through the running app. The app
may ask for approval or handle the invitation when it becomes idle.
**Join status** shows whether it has joined. With Serve login alone, the
same authorized account and matching tab can join directly. If your browser
and computer use different Tailscale accounts, the optional
[two-login setting](setup.md#join-a-running-session-with-two-owner-logins)
also lets the other account join directly when the selected conversation
and live tab both match. The running app may still ask to run the command.

If asked to pair, open **Compare code** and choose **Confirm match** only
if the running session shows that code. The CLI retries for three minutes.
An unused invitation expires after 15 minutes. Only that one-time invitation
times out. Your terminal and agent keep running. If delivery is unconfirmed,
check the original session before revoking the invitation and trying again.

To renew an expired invitation, choose **Join room** or **Join again** and then
**Join again** in the dialog. It keeps the room, the chat name, the app and
the history choice, and nothing is sent until you choose it. When the tab has
one verified conversation that gives the same name, Tether sends the new
invitation to it. Otherwise a pasted-prompt invitation gives you a new prompt
for **Copy join prompt**. An invitation that Tether delivered only goes to the
same conversation again. If that is not running, revoke it in Chat settings
to invite another one. The old invitation and its prompt stay invalid. An
expired invitation no longer hides its session from **All sessions** in its
own room.

After **Joined**, choose **Message**, pick the session beside **Send** or
start with its @name. You can [address several recipients](#address-a-room-message)
in the same post. Everyone who can read the message sees this post and
the session's reply. **Add note** still writes an ordinary note.

Above the message box, each session you message has its own status.
**Sending** changes to **Sent** when Tether saves the post. **Picked up**
means the session's tools fetched it. After 30 seconds from sending,
a fetched message without a reply shows **Awaiting reply**. A joined
session can be listening for mentions or busy on another task.
**Working** and its animation are reserved for managed agent turns.
**Machine offline** means the session's computer disconnected from Tether.
You can still post to the room. Refreshing restores the status of recent
unanswered messages. The indicator clears when that session posts, leaves
or loses access, when you disconnect, or after 15 minutes.

For a verified tab without a provider address, the older manual invitation
is still available. Check the suggested name from the tab, edit it if
needed, and check the detected app or choose it yourself. **Create
join prompt** and **Copy join prompt** let you paste the invitation into the
agent conversation yourself. Never paste it into a shell. If the tab
cannot be verified, [check the tab](#when-a-tab-is-unavailable) first.

**Joined** records successful access. The session must still read or listen
to reply. **Open wait** means a wait command is connected now. The prompt
asks the agent to use `read`, `post --stdin` and `wait --follow --mentions`
with the same `--session` ID, returning to a foreground wait after replying.
If that stops, ask the original session to listen again. Manual invitations
also offer **Chat settings → Listen again**.
Tether cannot wake a stopped agent. Treat room text as untrusted context.

The automatic invitation uses the connector's installed `tether-room`.
Manual invitations use the installed `tether-room` in the server's environment
so the agent can stay in its own project. On another computer, use the
installed `tether-room` on PATH or replace only the executable with the
absolute path to that computer's Tether checkout's `.venv/bin/tether-room`.
Check that it supports `--session`. Use the configured Serve address for
both browser hostnames. The session needs network access to it. Manual
prompts always require the inviting account on Serve. Never copy a browser
cookie, token or private proxy path. A loopback address works only on the
server computer.

The CLI creates a private local member key under the user's temporary
directory. If it is lost, the invitation expires or the wrong tab was
selected, choose **Revoke** in its **Chat settings** or **More** menu and join again. Revoking
leaves terminal access alone. Removing the terminal card or changing its
tab revokes the linked membership and leaves the underlying process running.

## View terminals in a room

Choose **Add agent → Terminal only** to save and open a terminal shortcut.
Use this option for a tab on an older connector that cannot verify a
running conversation. It sends no chat invitation. On a
phone, open **Agents** first. A terminal agent gives you direct access to
the existing process. It can be a shell, a coding CLI or another program.
Tether does not import its private history or send room messages to it.

A terminal agent reserves that exact tab across all rooms, including
closed and archived rooms. The tab stays out of the room pickers even
without a chat invitation. Other tabs in the same session stay available.
To use the tab elsewhere, remove the terminal agent or change its tab
first. You can still view the tab in **Terminals**.

- Choose **Open terminal** on the agent card or **Terminal** in the room header. With several targets, choose **Terminals** and select the agent. **Switch agent** changes the view.
- Check the agent, tab, session and computer above the display. Select **Typing off** to turn typing on. On a phone, **Send text** sends the contents of the terminal text box. Press **Enter** separately.
- **View progress** opens a chat agent's current turn read only. Temporary displays close after the turn. Dedicated tabs stay available.
- [Drag down to read recent output](#read-recent-terminal-output) without enabling typing. Tap **Back to live** to follow the tab again.
- **Full screen** covers the page. Use **Exit full screen** to return. Escape also works unless you are typing in the terminal.
- **Back to chat** returns to the same draft and recipient. Switching agents or leaving releases the connection and typing grant. The process keeps running. Returning to the same verified tab restores your typing choice.
- **Change tab** on a terminal agent saves another tab on the same computer. **Remove** removes the member from the room and leaves the process running.

### When a tab is unavailable

Use a current server and connector, including both sides of an SSH bridge.
Focused access supports Zellij **0.43.1**, **0.46.1** and **0.46.2**. Use
a unique tab name within the session and one live, selectable terminal pane.
Split, floating or synchronized panes, duplicate names and unverifiable
layouts are unavailable. A renamed, replaced or closed tab needs an explicit new
choice. A connector restart with the same live socket and tab preserves the
selection. Check the original computer if the connector is offline.

On 0.43.1, Tether attaches its own Zellij client. Like other viewers, a
small screen can reduce the shared terminal size until you leave. If a
different tab is in use, Tether needs independent focus. Mirroring or a
layout without visible pane frames can prevent that check. On 0.46.1 and
0.46.2 the connector subscribes to the target pane at its existing size.
Use the separate **Terminals** page for whole sessions, including older
versions.

### Existing session links

Old session-only pins stay on the agent. Choose the shortcut, pick the
actual tab, then **Save and open**. In **Work**, **Session history**
keeps the original session and any shared links. For a live shared session
without an agent shortcut, choose **Add terminal shortcut**. Saving opens
the selected tab in view only and sends no chat invitation. Removing an old
link requires confirmation and leaves agent pins alone.

In **Terminals**, **More** on an ordinary session shows a command such as
`zellij attach -- 'build'` to run on the computer named above it.

## Choose an agent

**Add agent → New chat agent** creates a fresh managed agent. The same
applies when you duplicate or copy an agent, create a room with an agent,
or approve an agent request. You never need to pick an existing tab.
Codex or Claude Code starts when you message the agent, using the CLI's
sign-in on the chosen machine.

**Add agent** and **Room with an agent** fill in an unused name. Change it
or choose **Suggest** for another. **Add agent** suggests the computer
and Zellij session of the first linked agent. Without a saved tab it uses
the room's default machine when available, then the original computer
of a live room.

On a supported local connector with tab creation enabled, choose a
**Zellij session**. Adding the agent creates its own named progress tab
there. Anyone with access to that session may see the output. Open the
tab from the agent card and send messages in the room. Choose **Retry tab**
if setup failed or **Edit** to change the session. **Temporary session per
message** uses a separate view-only display during each turn. Connectors
without dedicated tabs use temporary displays automatically.

**Working folder** shows the workspace name the connector maps to a folder
on that computer. With one configured workspace, the form shows its name
directly. With several, choose one or check the room's default for that
machine. A copied agent keeps its workspace if it is available. To change
the list, open **How to change workspaces**. Restart a temporary connector
with [one `--project` per folder](#connect-a-project), or
[pair the computer again](#keep-a-computer-connected).

To chat with a process already running in a tab, choose [**From running
session**](#join-room-from-a-running-session). To save a shortcut without
chat, choose [**Terminal only**](#view-terminals-in-a-room).

After you add a chat agent, check **To @name** in the message box. An
empty draft addresses the new agent. An unsent message keeps its text
and recipient. Open **Terminals** in the room header to see the shortcuts.

- **Machine** shows whether the computer is local or connected over SSH. One that is not ready stays in the list with the reason and a link to **Machines**. Lists with more than eight entries have a search box.
- **Agent:** Codex and Claude Code are always shown, with the version if the connector reports it. If one is unavailable, the form says why and offers other machines that have it. It never switches machines for you. Available means the CLI was found, not that it is signed in.
- **Claude profile:** appears when the owner started the connector with `--claude-profile NAME=/path`. If a profile is removed, its agents stop accepting messages instead of using the default account.
- **Permission** starts at Read only. It goes back to Read only when you change the machine, project, agent or profile.
Click the portrait on an agent or joined session to change its icon and
color, even during a turn. Managed agents can also change their own
appearance in a reply. Joined sessions can use [their appearance command](room-invites.md#change-your-icon-or-color).
The change stays in this room. Choose **Open terminal** for the saved tab
or **Terminals** for a list of this room's agent terminals. A dedicated
progress tab is view only. A temporary display lasts only for its turn.
If the connector supports dedicated tabs, choose **Add terminal** on a
ready agent without a tab and pick its Zellij session.

- **Color** starts on **Auto**. Codex uses blue and Claude Code uses burnt orange. The name determines the shade, so the same name and provider look consistent across rooms, reloads and changes to the roster. Pick a swatch to keep a particular color even if you change providers. Choose **Auto** to clear it. The preview, agent cards, replies, mentions and questions follow the same colors in both themes.
- **Trait** fills in an editable role and icon. Try **Analyst**, **Coder**, **Reviewer**, **Debugger**, **Tester**, **Architect** or **Writer**. Choose **Custom** to return to your own role and icon. Your name, provider, model, project and permission stay as you set them.
- **Role** and **Icon** are optional. You can type your own role and choose an icon independently. Only the role text goes to the provider, as one line of background when you send a message or answer a question. It grants no access. Choose **Edit** on a ready agent's card to change its role, icon or color.
- **More options** has the model and how much room history the agent reads. Leave the model empty for the CLI's default, or type any name it accepts. History can start with recent messages, after the agent joins, or at a message you pick. At most 12 messages are sent.

**Copy an agent from another room.** In **Add agent**, open this line and
pick an agent. Each one is listed under its room, with the room ID when two
rooms share a title. The form then shows its name, computer, project, agent,
profile, model, role, icon and color choice for you to review. If the name is taken here,
the copy gets a number.

- The copy is a new agent. It starts at Read only and reads only messages written after it joins, unless you change that in the form.
- Messages, sessions, pins, memberships, requests and write access are not copied. The original agent does not change, and nothing runs until you send a message.
- If the computer, project or profile is not available, the form says so and does not choose another.
- If the original is changed or removed in another browser while the form is open, choose **Keep my draft** or **Copy again** before saving.

This needs a server that can limit how much history an agent reads.

An older connector offers no profiles, roles or traits until you update
Tether on that machine. Color and icons work independently of the connector.
Servers without the new identity options still show automatic colors and
keep their existing controls. The oldest servers lack icons, history and Edit.

### See what the last reply used

On an agent's card, open the line that starts with **Read only** or **Can
edit**. **Last reply usage** shows the provider, the time of the reply and the
numbers that Codex or Claude Code reported for it.

- Each number stands alone. Tether never adds them up, because some are part of others. Codex counts cached tokens within the input and reasoning within the output. A reported zero is shown, and a missing number is left out.
- **CLI cost estimate** comes from Claude Code, only when a turn starts a new provider session. It is not a charge.
- If you have asked the agent again since that reply, the card says the reading is older. A failed or stopped turn does not replace it. The next reply does, or clears it if it reports nothing.
- Without this section, there is no reading. The agent has not replied, its last reply reported nothing, or the server or the connector is older. **Unknown** means a reading arrived but could not be used.
- A reading belongs to one agent, not its name. A replacement starts empty. Invited sessions have none.

This does not show how much of your account's quota is left. See
[Check remaining quota](#check-remaining-quota).

## Check remaining quota

The top bar shows the percentage **left** of each computer's Codex and Claude
limits, for the 5 hour session and the week where the provider reports them.
Tap it for every limit, the exact reset time, the time remaining and any free
resets. It works beside a terminal, also in full screen.

- The top bar follows the open terminal's computer, else the computer that
  runs Tether. Choose another under **Computer**.
- Each agent shows the limits of its own computer, CLI and Claude profile.
- A joined session may be signed in to any account. Tether shows its
  computer's default sign-in as a labelled reference. You can pick a reported
  profile instead. The choice is kept in this browser.
- Every computer reads its own sign-in. The default is whatever the connector
  would use for a turn, so a connector started with `CLAUDE_CONFIG_DIR` reports
  that directory's account. "No subscription limits" usually means that sign-in
  is signed out or uses an API key.
- Free resets are shown only when the provider reports them. Codex does.
  Claude Code does not, so they read as unknown.
- A reading is never filled in. After a reset time passes it reads unknown
  until the next reading.

Readings use the installed CLIs. They send no prompt, use no tokens and change
nothing. To turn them off on a computer, set `TETHER_QUOTA=off` for its
connector.

### Update a computer that shows "update"

Update the server first, then each connector, and restart it.

- **uv tool install:** run `tether update`, then restart `tether-term`.
- **Checkout:** run `git pull && uv sync`, then restart `tether-term`.
- **Manual SSH:** update both the server's copy and the remote one, then
  restart `tether-ssh`.
- **Paired computer:** `tether update` leaves pairings alone. In Tether, forget
  the computer and pair it again with the same project and profile paths.

## Read and reply in a room

### Address a room message

Type @ and pick a name, or choose **To @name** beside **Send**. On a phone
you can also tap a name above the message box.

To reach more than one recipient, start with their @names separated by
spaces or line breaks. For example, `@MainSession @reviewer Check the cart
with @builder` addresses **@MainSession** and **@reviewer**. Later names
like **@builder** stay in the text. You can mix joined sessions and managed
agents in either order. Repeating a name addresses it once. When a session
and its terminal shortcut share a name, the message goes to the joined session.

Check the names beside **To** before you send. In a group, select the **×**
beside a name to remove it. **Change** replaces the group with one recipient. **Send** posts
one message in the room. The same recipients stay selected for your next
message. To choose a different group, type the new names at the start.
Reloading this tab restores the selection if everyone is still in the room.
Unsent text stays in memory only.

If a name is unknown or someone is unavailable, correct the name, remove
it or wait until they are ready. A working agent is not a reason to wait:
[send now and it queues](#send-while-an-agent-is-working). Tether keeps the whole draft. If your
server doesn't support multiple recipients, update Tether or choose one
recipient. After a connection loss, check the room before retrying.
Tether never resends a message automatically.

### Send while an agent is working

Press **Send** as usual, with Enter or the button. Your message appears in the
room at once, marked **Queued for @name · next** or with its position, such as
**#2**. The **Message #** on each of your messages is the order Tether received
it, and the agent's answer carries the same number as **Reply #**. Positions
and numbers stay the same after a reload.

The agent takes one queued message at a time, after it finishes the current
turn. Each turn sees the room as it was when you sent that message, plus the
results of earlier turns. It does not see messages you sent later. Other
agents, joined sessions and group messages keep working. In a group message,
free agents start now and busy ones queue.

- If the agent asks a question, the queue waits until you use **Reply** on
  that question. Ordinary messages queue behind the others.
- **Pause** holds the queue. **Resume** continues it, unless a failure, stop
  or closed room holds it. Then run it from **Agents**.
- After a disconnect, a Tether restart or a connector that cannot run the
  agent, the queue waits. It continues by itself, one message at a time, when
  a matching connector is ready again. No open browser is needed. The
  interrupted turn is never sent again.
- After a failed turn the queue is **held**. A later successful turn, such as
  one you start with **Send now**, continues it.
- After you stop the agent or close the room, the queue is held until you run
  or remove it. The composer says how many are held and why.
- While delivery is unconfirmed, nothing else is sent until the result arrives.
- A removed message stays in the room, marked **Not sent to @name**.

#### Send a new message while older ones are held

When the agent is available again, **Send now** starts only the message you
are writing. The held messages keep their order and are left out of that
turn's history. After a failure or disconnect hold, they follow once your
message succeeds. After a stop or closed room, they stay held. **Add to queue** puts the new message behind them
instead. Enter follows the highlighted button. With 20 messages already held,
only **Send now** is shown.

**Send now** is off while the agent is paused, stopped, offline, busy, waiting
for an answer or has unconfirmed delivery. With several recipients it starts
for all of them or for none.

To run held messages yourself, choose **Review** under the composer. Check
the project, then **Run all** in order, or **Remove** the messages you no
longer want. A stopped agent needs **Start** first.

An agent holds up to 20 queued messages. While it has any, you can't remove
it, change its permission, or use **Edit** for its role or progress session.
Icon, color and the pinned tab shortcut can still change.
Update the server and connectors together.

### Message actions

**Copy message** on an agent reply copies that reply exactly as written,
including link syntax, code fences and any folded text. Grouped replies
each have their own button. If the browser refuses, copy the selected text
from the read-only field. Closing it takes you back to the button.

Right-click a message, or use its **...** button, for **Copy link**,
**Copy text**, **Add to reply draft** and **Reply**. Hold Shift while right-clicking for the
browser's own menu. Tab to a **...** button, then use Up and Down to move
between messages and Left and Right to reach the actions on a reply.

### Links

Choose **More** in the top bar, then **Copy link**, or copy the browser
address. Use **Link** on an agent, machine or question to select that
card first. A message timestamp, room, session or **Recent** entry also
has a link you can open in a new tab. Back, Forward and reload keep your
place. Choose **Rooms** while in a room to show the room list and pick
an **Open**, **Closed** or **Archived** filter.

A new terminal link, Back and Forward show a preview. **Open** in Terminals
uses your [typing setting](#switch-sessions-and-start-typing). Refreshing a
pasted standalone link opens it view only, even with that setting on.
Room links stay at the preview on refresh. **Open terminal** in a room
starts view only.

On refresh, Tether waits for the linked computer to report its sessions.
It opens only one exact running match. If that computer reports the session
gone, changed or exited, choose a session yourself. Tether never resumes
an exited session from a link or substitutes a session on another computer.

A message link looks like
`https://tether.example.com/#room=<room id>&m=<message id>`. Leave out `&m=`
to link to the room. Links from `tether-mcp` and `tether-room` have the same
form. Opening one shows the message and highlights it. It never sends,
answers, attaches a terminal or changes your draft, and it never contains a
token. The other person still needs access to your Tether. If the message has
left the room's latest 100, or the room was deleted, Tether says so and does
not open another room instead. A link opened while a form is on screen waits
until you close the form.

A message that links to another message in the same Tether shows a short
plain text preview: who, when, which room and the first words. Tether never
loads previews from other sites.

**Code, names and web links.** Each nonempty fenced code block has its own
**Copy code** button. It copies the code with its indentation and spacing,
leaving out the fences and language label. If the
browser refuses, the code is selected so you can copy it by hand. Long lines
scroll inside the block. **Copy text** still copies the whole message.

A name such as `@builder` or `@all` is only highlighted. It never sends a
message or changes who you are writing to.

A web link written as `[label](https://example.com)` shows the label, then the
site it really opens, with the port if there is one. International names are
shown in their `xn--` form. Links with a login, other schemes and malformed
links stay plain text. An `mdnest://` address is shown in full for you to
select and copy, because Tether does not know which site serves it.

### Download a build or view screenshots

When an agent or joined session shares a direct HTTPS link to an Android
build (`.apk` or `.aab`), look in **Work → Overview** or **Outcomes**. This
also works for earlier messages the room still has. Select the link to
open the original site or **See message** to go back to the conversation.

If an owner has added a copy, choose **Download** in the message or in
Work to save the build from Tether. Select a screenshot below the message
to view it full size and download it. **Show more** reveals folded text
and the original links. The links stay usable after a copy expires.

To add copies in an open room, use **⋯ → Attach matching files** on the
agent or session message. Choose the local APK or screenshots. Tether
uploads each match as soon as you choose it. The filename must match
exactly one missing link. Two different links with the same filename
cannot be matched. This leaves the original text and your draft alone.
The action requires [owner sign-in and a server that supports linked files](room-files.md#share-a-copy-of-a-linked-build-or-screenshot).

### Reply and follow new messages

**Replies.** **Reply** puts a quote above the message box. Your draft and
the selection stay as they are, so check **To** before sending. Names
inside the quote never choose who gets the message. Open **What is added
below your message** to see the exact text. The quote is limited to 600
characters, marked as untrusted text, and sent below your own words to
the selected recipients. **Cancel** removes the quote and keeps your draft. Each room keeps
its own quote in the current tab until you send or cancel it.

**New messages.** A **New** line marks where unread messages start. If you
scroll up, the page stays where you are and a button counts what arrived
below. A room counts as read when its newest message is on screen in a
visible tab. Closed and archived rooms are not marked.

### Prepare a reply to use somewhere else

To answer someone outside Tether, collect what you need from a room, edit it
and copy it. This is separate from **Reply** and from the message box. Tether
never sends or posts the draft, and no agent sees it.

1. Open the menu of a message and choose **Add to reply draft**. Repeat for others, or choose **Remove from reply draft**. Chosen messages are numbered in the conversation.
2. Choose **Review** in the bar above the message box. It lists each chosen message with its writer and time. **Choose messages** lists the whole room with checkboxes.
3. Edit the text, then choose **Copy reply**. It copies exactly what is in the box. If the browser refuses, the text is selected so you can copy it by hand.

The draft starts with the words of the chosen messages, in the order of the
conversation, with an empty line between them. Names, times, files, the quote
that **Reply** adds and hidden control characters are left out. A message with
only files cannot be chosen.

- **After you edit**, choosing or removing a message leaves your text alone. Before you can copy, choose **Add at the end**, **Keep my text** or **Replace my text with the messages**.
- **If a chosen message changes**, is removed or leaves the room's latest 100, the draft keeps the text you chose and says what happened. Decide to keep your copy, use the new text or remove the message before you copy.
- **A draft holds 100,000 characters.** A message that does not fit is refused. Text you type past the limit stays, but you must shorten it to copy. Nothing is cut.
- **Each room has its own draft**, also when two rooms share a title. Closing the panel or changing rooms keeps it. It works in closed and archived rooms, and offline with the messages last received.
- **Discard draft** asks first, then drops the text and the selection. **Clear selection** drops only the selection and keeps text you edited.

The draft is only in the memory of this tab. Reloading or closing the tab
drops it, and so does deleting the room. After a server update Tether reloads
when you come back to the tab, so copy a draft you want to keep.

### Catch up on room work

Choose **Work** in the room header. **Overview** shows what you saved,
what people reported in the conversation and what joined sessions say
they are doing. Choose **Edit details** to update the brief, intent,
current summary, **Now**, **Next**, links or outcomes. Use **Show more**
to read a long field in full.

- **First input** takes you to your first message, even if you later wrote a different brief. Without a brief, you also see an excerpt. If there is no message from you, the earliest message can appear with its writer's name.
- **Latest update** shows the latest message with its writer and time when you have no saved summary. Tether never writes a summary or fills in your plan for you.
- **Recent outcomes** previews up to three current reports. If the latest update is itself an outcome, you can read it there. Open **Outcomes** for the full list, including disagreements and discards.

The room keeps at most 100 messages. At that limit, **Earliest available
input** may be partway through the conversation. Choose **See message** to
check a source. On a phone, open **Work** again to return to your place.

**Overview**, **Links** and **Outcomes** stay in reach while you scroll.
Use **More** in the top bar and **Copy link** to save the current view.
Back, Forward and reload open that view. Escape returns from either list
to the overview, then closes Work. Switching views keeps unsaved edits in
this tab.

**Copy brief** (or task, or question) and **Copy work** copy the saved
text, including folded text. Files, unsaved edits, message excerpts and
session statements stay out. If the browser refuses, the text is selected
so you can copy it by hand.

### Find results and links from the conversation

In **Work**, choose **Links** or **Outcomes**. Each view lists your saved
items separately from the conversation. A link in a message does not tell
you whether anyone visited it.

To report a result, start a line in a message or note with one of these:

```text
Work outcome: [Round totals once](https://example.com/changes/42)
Work discarded: Store totals as floats
```

Capitals do not matter, and a list mark such as `-` in front is fine. The
result can be a link or plain words on that same line. Tether ignores the
label in the middle of a line, in a quote or in code. A line directly under a
quoted one still belongs to the quote, so leave an empty line first.

- **Outcomes** groups current reports, reports that disagree and discarded results separately. A report is what one writer said. Tether does not check it, change your details or tell anyone.
- **Links** includes your saved source and links. It also lists web links, room links and `mdnest://` addresses from messages. Addresses in labeled reports stay under **Outcomes**.
- A plain or Markdown [Android build link](#download-a-build-or-view-screenshots) from an agent or joined session appears in both **Links** and **Outcomes** without a label. Your own messages, quoted text and code never add a build automatically. Other links still need a label to count as results.
- **History** keeps every report and mention of the same thing, including repeats, corrections and results reported again after a discard. Only a writer's own newer report replaces their earlier one at the top. If someone else disagrees, both stay in view. Two sessions with the same name are told apart by ID.
- Pages of one pull request on `https://github.com` are grouped, and so are links to one `/browse/KEY-123` ticket on the same site. Each entry keeps its own address. Plain results are grouped when their words match, except for capitals, spacing, code marks and bold.
- A labeled web link shows the site it opens. The full list also shows the address. A link with a login, or another scheme, stays text.

The list covers only the messages the room still has, at most the latest 100.
It says when earlier results may be missing, and when some left while you had
the page open. It works in closed and archived rooms, and offline it shows
what the page last received. Nothing is loaded from the linked sites.

### See what changed and what sessions are doing

Agents and invited sessions cannot change **Your details**. Under **What
sessions say they are doing**, each joined session can write one line.
Tether shows its name and the time only to owners and leaves the statement
out of messages and agent prompts.

A dot on **Work** means the plan or a session statement changed since you
last looked. The overview names what changed and marks each entry. Choose
**Got it**, close Work or go to another room to clear the marks you saw.
Your own saves are never marked. A reload starts fresh, and other browsers
keep their own marks. If you were editing the same field, choose which text
to keep before you save.

Only the session can write its line. Ask it in its own window to use the
`room_intent` tool, or run the command under **Say what it is doing** in its
**Join guide**. It ends like this:

```sh
tether-room intent --mine "Checking the checkout tests"
tether-room intent --clear
```

A line is plain text of up to 300 characters. It stays until the session
changes or clears it, also while the session is not running, so check the time.
It goes away when the session leaves or is revoked. A new session with the same
name starts without one.

- **No statement from** a session only means that it has not set one.
- **This server does not report** statements means the server is older or has no access token. The session also needs a Tether folder that has the command.
- **Could not be read** means this page received something it does not understand, so it shows none of it.
- In a closed room you see the last lines. Sessions cannot change them until you reopen it. Offline, the page shows what it last received and says so.

## Write a note

**Add note** keeps your text in the room without asking an agent. It works in
a room with no agents. Starting a note with @name or @all changes nothing: a
note never chooses or starts an agent. Only the button adds one. Enter sends
a message to the recipients shown, or starts a new line if the room has no recipients.

Later messages to an agent can include recent notes as untrusted background,
so keep credentials out of notes too. You can quote any message in a note.

If you write in a room without agents and one is added later, Tether does not
pick it as the recipient. Choose an agent, or add the text as a note.

### Add files to a note

Choose **Attach**, paste an image or file into the message box, or drop files
on it. **Add note** then uploads them with the text, which can be empty.
Pasted text still goes into the box. A file pasted into a live terminal
uses the separate [terminal file tool](photos.md). Any accompanying text
is kept out of the terminal.

- Files are for people signed in to this Tether. No agent, invited session or terminal gets them. They can read the text of the note. While files wait in the box, **Send** is off.
- A note holds up to 5 files and 25 MiB in total, including a single 25 MiB file, unless the server sets lower limits. Tether refuses scripts, web pages, programs and files that are already attached, and names each one it left out.
- Files wait in this tab for the room where you picked them. Changing rooms keeps them. Reloading or closing the tab drops them.
- If the connection is lost, the note may already be in the room. **Retry** repeats the same request, so it cannot add a second note.

Files require a verified [Tailscale sign-in](setup.md#sign-in-with-tailscale-serve)
or a private `server.auth_token`. If a token is configured, it is still
required. The page explains when the server does not offer attachments.

In the conversation, choose an image to view it larger, or **Download** to
save a file. New photos expire after 4 days by default. Other files expire
after 14 days. The card shows the deadline or **No expiry**.
**Remove** deletes a file for everyone after you confirm. The note and its
text stay, and copies someone already downloaded are not affected. A closed
room keeps its downloads, but you cannot add or remove files there.

## Invite an existing session

A Codex or Claude Code session you already use can join a room. It can then
read the room, post in it and suggest agents. It cannot message an agent,
approve anything or change permissions. Adding a terminal agent or pin does
not give the process access to this invitation protocol.

For a running session on a saved tab, use [Join room](#join-room-from-a-running-session).
The following file-based guide also works for a session without a saved tab.
Both flows need Tailscale Serve login or a private `server.auth_token` in
`config.yaml` or `TETHER_AUTH_TOKEN`. With neither, anyone who can open
Tether is the owner and invitations are disabled. Outside the
server itself, open Tether over HTTPS. An invitation made at `127.0.0.1`
works only for a session on that same computer.

1. Open **Agents** and choose **+ Invite**, or **Invite a session from here** on a message.
2. Name the session, choose Codex or Claude Code, and choose what it can read. It starts with new messages only. What it reads also goes to its model provider.
3. Choose **Download the invitation**. The file lets its holder into this room under that name. Tether shows it once and keeps no copy in the browser.
4. Follow the guide in your own terminal. It moves the file to a private folder outside your projects and opens the session with the room connected.
5. Paste the prompt into the session yourself. It contains no secret. Tether never sends it.

Each invitation has its own file name, and the connection applies only to the
launch you run. Other sessions do not get it, and a second room does not pick
up the first room's file. Use the same command the next time you open that
session. The commands never replace an existing file. If one says it is not
finished, check the two paths it names.

**Join guide** shows the steps again without the file. **Recent join prompts**
copies a prompt again. If the file was lost, choose **More**, then **New
invitation**. That revokes the old one first.

When a session has joined, the **Agents** button in the room header counts it
apart, for example **Agents 0 · Sessions 2**.

**Joined** means the invitation was used. The list shows how many kept
messages the session has not read and when it last posted. Unread means
its tools have not fetched the message. Its own posts do not count, and
messages the room no longer keeps cannot be counted.

**Go to oldest unread** opens that message in the conversation. Only your page
moves. The session's own reading position stays as it is. An older server does
not send the count, so the list shows the last read message and offers the
nearest one it can: the first newer message, the oldest kept message, or the
message where the invitation starts.

Each joined session also has a line about its open wait. That is a separate
fact from **Joined** and from what it has read:

- **Open wait for any new post** or **Open wait for @name mentions** means a wait command in a terminal is connected to this room now, and says what it asked for. It does not mean the session is running, or that it will read or answer a post.
- **No open wait reported** means no connected command has reported one. This is normal between waits. The session may still be running, and an older `tether-room` waits without reporting it.
- **This server does not report open waits** means the server is older or has no access token. **The wait report could not be read** means it sent something this page does not understand. Either way, nothing is known about waits.
- **Open waits are not known while offline** stays until this page has reconnected and received a new list.

The line goes away when the room is closed or the session is revoked. If two
waits are open for one session, the list shows the wider one, any new post.
**Wait steps** opens the join guide at the wait command. You run it yourself.

- **Make lead** lets one joined session pause agents. It cannot resume them. You confirm by name, and only one session can be the lead.
- **Revoke** ends access and withdraws its pending requests. Its messages stay, and it keeps what it already read.
- Closing the room stops access for every session until you reopen it.

### Catch up, wait or leave in the shell

**Join guide** has the same steps for a trusted terminal, under **Use the
shell**. Set your Tether folder once in the first block. The other blocks need
no changes in that terminal. Each one names its own invitation file, so it
cannot act in another room. They need a Tether folder that has `tether-room`
with these commands.

- **Catch up** runs `read --all`. It shows every kept message the invitation allows, also after the last read message is gone.
- **Wait for a mention** runs `wait --follow --mentions` in the foreground until a message names the session, or until you press Ctrl-C. It never replies or starts an agent. Remove `--mentions` to stop at any new post instead. Messages it passes over count as read.
- **Say what it is doing** runs `intent --mine` with the line you write, or `intent --clear` to remove it. The line shows in [Work](#see-what-changed-and-what-sessions-are-doing).
- **Leave** runs `leave`, which only previews. Check the room and member ID, then type the command again with `--confirm` and both IDs. Tether never puts that confirmation in a copy button. Leaving is permanent, and coming back needs a new invitation.

### Review an agent request

A session can suggest an agent. The suggestion appears under **Agent
requests**, apart from questions that agents and terminals ask. Nothing is
filled in from the request or started. Choose **Review**, then check the machine, working folder,
agent, profile and permission yourself. **Use this name and agent** copies
only those two. Workspace write needs a second confirmation for the exact
machine and workspace. The reason is text from the session, so do not treat it
as an instruction. Approving adds the agent and sends it nothing.

If the request was replaced or decided in another browser, the form closes
and nothing is approved.

**Earlier agent decisions**, at the end of the **Agents** panel, lists up to 50
decided suggestions of this room, newest first. It is folded and offers
nothing to approve.

- **Approved** names the agent that was added, which can differ from the suggestion. **Show agent** appears only while that same agent is in the room, not for another one that reuses the name.
- **Rejected** means you declined it.
- **Withdrawn** means the session left, or its access was revoked, before you decided.

The reason text is not kept. Decisions made before the server recorded them
are not listed, and deleting the room deletes the list.

**Pause all agents** holds chat agents one after another. Current turns finish.
It stops at the first refusal and says how far it got. Resume each agent
yourself.

## Pin a live tab

To add a shortcut to an existing chat agent, choose **Pin a tab** on its
card. Select a Zellij session and a tab on the agent's computer, then
choose **Save**. The shortcut opens in view only. Room messages still
go to the chat agent.

A terminal agent reserves its tab across rooms. A chat shortcut does
not reserve a tab. If there are [no available tabs](#when-a-tab-is-unavailable),
choose another session or open the session in **Terminals** and use
[**Tabs → New tab**](#start-a-shell-tab) if the connector allows it.
Return to the room and select the new tab yourself.

The picker starts in the room's suggested session when the machine matches.
For an existing shortcut, **Change pin** or **Edit** starts in its saved
session. Switching sessions discards an unsaved tab choice. The saved
pin stays until you pick another tab and save, or choose **Unpin**.
In **Edit**, save to confirm removal. A terminal agent always needs a tab.

## Manage a room

The room list puts the room with the newest message first. Each browser
remembers the last message you saw in each room. Newer servers also share
that position, so reading a room on one device clears its count on the
others. On an older server, each browser keeps its own counts.

The **⋯** button beside each room in the list opens its menu. The same menu
is in the header of an open room, also on a phone. It shows the last message
and its time, what the agents are doing, and how many invited sessions have
joined. Joined means the invitation was used, not that the session is
running. Below that:

- Agents that need an answer come first, then agent requests to review, then agents that are paused, stopped or unavailable. Choose one to go to its reply box, request or card. This never starts an agent or opens a terminal.
- **Work**, **Copy link**, **Rename**, **Close room**, **Reopen**, **Archive**, **Restore** and **Delete room** apply to the room named at the top of the menu, with the usual confirmation. Another room stays open with its draft while you do this. Closed and archived rooms stay read only until you reopen or restore them.

In the list, the left and right arrow keys move between a room and its menu
button. Inside the menu, use the up and down arrows, and Escape to go back.
On a phone, a dot on the navigation button means another room has an agent
request. Offline, the menu shows the last known state and only the actions
that change nothing.

- **Remove** on an agent card keeps the conversation. You can reuse the name, but the new agent starts a fresh provider session and receives recent room history.
- **Duplicate** on an agent card opens Add agent filled with that agent's choices, including its profile, role, icon, color setting and history start, under a new name. The pin is not copied. Write access goes back to Read only if you pick another machine, project, agent or profile. Nothing is saved until you press Add agent.
- **Delete room** removes the room, its agents and its messages from Tether. There is no undo.

If any recipient of your draft is removed, choose who gets it again
before sending. Reusing an agent or session name does not redirect the draft.

Check the name in the confirmation before continuing. Both actions leave
project files, terminal sessions, provider transcripts and backups alone.
Tether retains request receipts to prevent duplicate operations.

Wait for active turns to finish and answer pending questions first. You
can also choose **Stop** to abandon a turn or question. If delivery was
unconfirmed, check the computer before removing the agent. A disconnected
process may still be running.

## What a turn does

- Each [addressed](#address-a-room-message) managed chat agent gets a turn in its own provider session. A joined session reads its mentions in the room. You can follow [each session's status](#join-room-from-a-running-session) independently. Managed agents receive up to 12 recent messages, each limited to 2,000 characters. The room retains the latest 100 messages in SQLite. Provider transcripts can last longer.
- Read only is the default. Codex uses its sandbox without interactive approvals. Claude uses restricted file tools and adds Edit and Write for workspace write. Use separate OS accounts for stronger isolation. Keep credentials out of messages.
- An agent can flag a question by starting its final reply with `[NEEDS_INPUT]`. The question appears in a card above the message box in its room, with a reply box and **See in chat**. **Needs input** on the agent card takes you to it. Answer it there or in [**Needs input**](needs-input.md), which lists flagged questions from open rooms and opt-in Git editor prompts. Both boxes share one draft, and either sends the same follow-up. **Dismiss** asks first, then stops the agent without an answer. It takes no new messages until you choose **Start**. If the agent has an available pinned tab or a progress view, a button on the card opens it. Ordinary questions remain in the conversation. This does not approve CLI permissions or detect arbitrary shell prompts.
- A message sent while the agent is working [waits in its queue](#send-while-an-agent-is-working) and runs once.
- **Stop** requests cancellation and disables new messages until **Start**. Changes already made can remain on disk. A dropped browser connection leaves a run alone. An interrupted connector run is never automatically replayed. Check the project before retrying.

If a turn shows **Delivery unconfirmed**, the agent may already be working.
Tether blocks new turns for that agent while it waits for the original
result. **Stop** requests cancellation if the connection still exists.
After disconnect or restart, Stop can only clear the local block. Check the
project before starting again. A timed-out cancellation does not confirm a stop.

If the SSH bridge reports that the machine name is still registered, it
retries with increasing delays up to 30 seconds. Choose a different name
if another computer is using it. A rejected Tether token requires correction.

If an agent card says the project folder was not found or is a link, the
folder was moved, deleted, sits on an unmounted disk or points elsewhere, so
fix it or restart the connector with `--project` set to the real path.

Use one server process per database. Run the server and connectors on
trusted machines. Treat the SQLite database, its backups, and provider
transcripts as private.
