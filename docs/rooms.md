# Rooms and SSH

A room stores a named conversation and its agents. A connector starts
a coding CLI only when you send a message. Use a separate room for each
trust boundary. Providers can receive recent messages from other agents
in the same room, even across machines.

## Connect a project

Run the connector as the user who can run Zellij and the signed-in CLI.
Use the same Tether version on both sides. Omit all project flags for
terminal access alone.

```sh
uv run tether-term --machine studio --project api=/work/api --project site=/work/site
```

**Machines** lists installed providers and project aliases. Discovery
checks for supported CLI flags, so check login and model availability on the host
if a turn fails. Use current Codex CLI with sandboxed exec or Claude Code
with restricted mode. Custom shell wrappers are skipped. Set
`TETHER_PROVIDERS=codex` or `TETHER_PROVIDERS=claude` on the connector
to offer only that provider. Codex runs without user config and custom
exec policy rules to avoid inheriting local integrations and grants.

## Reach a computer over SSH

First connect normally and verify the host key. Configure key-based
login and any nonstandard port in OpenSSH. Install Zellij, Tether and the
coding CLI on the remote host. Check the non-interactive SSH PATH.
Start the bridge beside the server and leave it running.

```sh
uv run tether-ssh user@host --machine lab --project api=/work/api \
  --remote-bin /opt/tether/.venv/bin/tether-term
```

Omit the last option if tether-term is on the remote PATH. The bridge
uses strict host checking, disables agent and port forwarding, and
authenticates to Tether locally. The remote connector uses standard
input and output. Keep shell startup messages off standard output.

## Start a new terminal

**New terminal** in Terminals and in a room starts a separate Zellij session
on a computer you pick. It needs no coding agent. It is off by default. Turn
it on where the connector starts, for a direct connector or for the SSH bridge.
Under **Machines**, **Allow new terminals from Tether** adds the option for you.

```sh
uv run tether-term --machine studio --allow-new-terminals
uv run tether-ssh user@host --machine lab --allow-new-terminals
```

Both sides of an SSH connection need a version with this option. The browser
cannot turn it on or off. Restart the connector without it to turn it off.
Anyone who can open your Tether can then start a shell as the connector user,
so keep the service private. Connectors without the option still open their
existing sessions.

- The connector picks a name such as `term-3f9a0c12` and runs a fixed Zellij command. The session uses that computer's own Zellij settings and default shell, and starts in the home folder. Tether sends no command, path, name or text.
- The terminal opens view only once the connector confirms it. Choose **Enable typing** to use it. **Detach** leaves it running. Creating one from a room changes nothing in the room, and nothing you write there is typed into it.
- If you close the dialog or move on before the answer arrives, a notice offers to open the terminal instead of replacing what you are looking at.
- If the answer is lost, the terminal is **not confirmed** and may exist. Tether never tries again by itself. Check the session list first.
- Each computer creates one terminal at a time and allows 16 running terminals started this way. Close them on the computer or by typing `exit`.
- Tether settings, its token, and proxy addresses that contain a login are left out of the terminal's environment. Other variables of the connector process are inherited.

## Create a room

Choose **New room**, enter a title and pick a starting point.

- **Empty room** needs no machine. Add agents whenever you are ready.
- **Room with an agent** also asks for the agent's name, machine, project, provider, model and permission. Machines are marked local or SSH. Permission starts at Read only, and goes back to it if you change the machine or project.

An agent answers messages in the room. A terminal is a live Zellij session
that you open and type in yourself. You can pin one from the selected machine
while creating the room. The pin is only a shortcut. Creating a room never
sends a message, starts a turn or types into a terminal.

The room, agent and pin are saved together. If the machine, project or
session is no longer available, nothing is saved and the form says what to
change. A machine that disconnects is never replaced by another one for you.

## View terminals in a room

Choose **Terminals** in the room header. The conversation stays beside the
terminal on wide screens. On a phone, **← Room** takes you back to the draft
and recipient you left. Choosing a terminal never changes who gets a message.

- **View progress** on an agent card opens the current turn's read-only display. Its tab closes when the turn ends.
- A **Pin** tab opens the Zellij session you picked for that agent. The shell is separate from the agent's coding CLI.
- Use **Open a session** to choose another live session by name and computer, or **New terminal** to start one. These extra tabs stay in this room until the session ends, you detach it or you reload the page.

Check the computer and session above the display before choosing **Enable
typing**. Switching tabs, leaving the room or choosing **Detach** releases
the current connection and leaves the process running. Each connection
starts view only, including after a reconnect. Progress always stays read only.

## Pin a terminal session

For an interactive shell, choose **Pin a session** on the agent card.
On a phone, open **Agents** first. Pick a Zellij session on that machine.
The shortcut appears across browsers. Choose **Change pin** to replace or
unpin it.

## Manage a room

The room list puts the room with the newest message first. Unread counts
are per browser: each browser remembers the last message you saw in each
room, so another device keeps its own counts.

- **Remove** on an agent card keeps the conversation. You can reuse the name, but the new agent starts a fresh provider session and receives recent room history.
- **Duplicate** on an agent card opens Add agent filled with that agent's machine, project, provider, model and permission under a new name, and saves nothing until you press Add agent.
- **Delete room** removes the room, its agents and its messages from Tether. There is no undo.

If a draft was addressed to a removed agent, choose a recipient again
before sending. Reusing the name does not redirect the draft.

Check the name in the confirmation before continuing. Both actions leave
project files, terminal sessions, provider transcripts and backups alone.
Tether retains request receipts to prevent duplicate operations.

Wait for active turns to finish and answer pending questions first. You
can also choose **Stop** to abandon a turn or question. If delivery was
unconfirmed, check the computer before removing the agent. A disconnected
process may still be running.

## What a turn does

- Type @ in the message box and pick an agent from the list, or tap the **To @name** label next to Send. On a phone, the agent chips above the box do the same. Only an @name at the start of the message chooses the recipient. Otherwise the message goes to the agent you last addressed in that room. Each agent has its own provider session. Tether sends up to 12 recent messages, each limited to 2,000 characters. The room retains the latest 100 messages in SQLite. Provider transcripts can last longer.
- Read only is the default. Codex uses its sandbox without interactive approvals. Claude uses restricted file tools and adds Edit and Write for workspace write. Use separate OS accounts for stronger isolation. Keep credentials out of messages.
- An agent can flag a question by starting its final reply with `[NEEDS_INPUT]`. The question appears in a card above the message box in its room, with a reply box and **See in chat**. Answer it there, or under **Needs input**, which lists questions across all rooms. Both boxes share one draft, and either sends the same follow-up. Ordinary questions remain in the conversation. This does not approve CLI permissions or detect arbitrary shell prompts.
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
