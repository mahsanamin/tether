# Tether

**A self-hosted workspace for Codex, Claude Code and Zellij.**
Pick up a conversation, answer agent questions and use your terminals from a
phone or laptop.

Why is a three-item cart still full price? `@Reviewer` (Codex on `studio`)
spots the off-by-one error. The discount starts at four. Ask `@Tester`
(Claude Code on `laptop`) for “a regression test for that boundary.” It sees
the first reply and gives you a test for two and three items.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/room-dark.png">
  <img alt="Cart discount room. Reviewer spots quantity > 3 instead of >= 3. Tester supplies a pytest regression test for two and three items." src="docs/room-light.png">
</picture>

## Try it on one Mac

Install [uv](https://docs.astral.sh/uv/) and [Zellij](https://zellij.dev/).
For chat, install and sign in to Codex CLI or [Claude Code](docs/rooms.md#check-claude-code-sign-in)
on that Mac. Terminals work without an AI account.

Start the server and leave it running.

```sh
git clone https://github.com/mahsanamin/tether.git
cd tether
uv sync
uv run tether
```

In a second terminal in the same checkout, start the connector. This names
the checkout `app`. For terminals alone, omit `--project app="$PWD"`.

```sh
uv run tether-term --machine studio --project app="$PWD"
```

Open [Tether on this Mac](http://127.0.0.1:4444). Look for `studio` in
**Machines**, then try either path.

- **Ask about the code.** In **Rooms**, choose **New room → Room with an agent**.
  Check **Machine** (`studio`) and **Working folder** (`app`). Choose your
  CLI under **Agent**, set **Name** to `reader` and keep **Read only**.
  Keep the suggested **Room title** (`app · @reader`) or enter your own.
  Choose **Create room** and send `@reader Read README.md. How do I connect my phone?`
- **Open a terminal.** If needed, start `zellij --session demo` in another
  terminal. In **Terminals**, choose `studio` and open a session in view
  only. Select **Typing off** to turn typing on.

## Work in a room

Use **Add agent → New chat agent** for a [fresh agent](docs/rooms.md#choose-an-agent).
On a phone, open **Agents** first. Pick a recipient or start with its `@name`.
To ask several agents at once, start with their names together, for example
`@Reviewer @Tester Check the cart total`. Check the recipients before sending.
Each selected managed agent gets a separate turn. Joined sessions read the
same post in the room. Providers can see recent room history across computers.
Keep private projects in separate rooms.

On supported local connectors, select a **Zellij session** for a dedicated,
view-only progress tab or use **Temporary session per message**. Choose
**View progress** to watch the run. Send your next message in the room.

- Select an agent's portrait to change its icon or color. To grant write
  access, choose **More → Allow edits** on its card and confirm.
- **Needs input** collects flagged questions and [optional Git editor prompts](docs/needs-input.md).
  [**Work**](docs/rooms.md#catch-up-on-room-work) shows the plan and reported outcomes.
  Use **More → Copy link** in the top bar to [save your place](docs/rooms.md#links).

### Pick up a running conversation

With [owner authentication](docs/room-members.md#before-inviting-a-session),
choose **New room → Running session**. Find your Codex or Claude Code
conversation, select **Choose session**, review the details and select
**Create room and attach session**.

In an existing room, choose **Add agent → From running session**. Pick the
**Machine**, then the **Zellij session**, then the tab. For a verified
conversation, choose **Attach session to room**. If only the app is detected,
choose **Add & get invite**, create the invitation and paste the prompt
into that conversation.

The session keeps its model, history and permissions. It can read room
messages posted after the invitation. [Compare codes](docs/rooms.md#join-room-from-a-running-session)
if prompted. Once it says **Joined**, choose **Message**.

For a shortcut to a Zellij tab without chat, choose **New room → Terminal only**.
Use **Open terminal** and **Back to chat** to move between the two.
You can also [open a saved room from Terminals](docs/rooms.md#open-a-room-from-terminals).

## Use your phone

**Keep the whole service private, including WebSockets.** A token covers
only some routes. Tether is for one operator. Anyone with owner access can
type as the connector user and allow agent edits. A project sets a working
folder without isolating the operating system account.

Set up [Tailscale Serve login](docs/setup.md#sign-in-with-tailscale-serve)
or a [private HTTPS proxy](docs/setup.md#connect-a-phone-and-a-second-computer).
Join the network on your phone and open the Mac's private HTTPS address or
[your own hostname](docs/setup.md#use-a-private-browser-hostname).

In **Terminals**, pick the computer above the session list. Use
[**Tabs**](docs/rooms.md#switch-zellij-tabs) to switch tabs or **Show full session**
to see split panes. With typing off, drag down to read earlier output and
tap **Back to live** to catch up. You can use **Copy / Links** to [copy text, paste and open links](docs/rooms.md#copy-text-paste-and-open-links).
On a direct connector, `--allow-new-tabs` enables [**Tabs → New tab**](docs/rooms.md#start-a-shell-tab).
`--allow-new-terminals` also allows new sessions.

### Where do files go?

- **To a computer.** Choose [**Files**](docs/photos.md) or the photo icon in
  a live terminal. Pick up to six files, each up to 25 MiB. Check the
  destination, then choose **Share file** or **Share photo**.
  **Copy path** gives you the path on that computer, even over SSH.
  Sharing works in view only and sends no keystrokes.
- **To a room.** With owner authentication, choose **Attach** and add a
  [room note](docs/rooms.md#add-files-to-a-note). The files stay on Tether
  for signed-in readers. Agents can see the note text, but don't get the files.
- **With a build.** Android build links from agents and joined sessions
  appear in **Work → Outcomes**. Choose **⋯ → Attach matching files** on
  the message to [share a local APK or screenshots](docs/room-files.md#share-a-copy-of-a-linked-build-or-screenshot).
  You can then download the APK from Work or chat and open images inline.

## Add another computer

Install uv and Zellij on the other computer. In **Machines**, choose how
to connect. For chat, select **Enable coding agents** and enter the full
paths of trusted projects before generating the command.

- **Direct.** At the private HTTPS address, choose **Connect a computer → Directly**
  (or **Add computer → Direct · Temporary** with the SSH manager).
  Enter a name and choose **Show command → Install and connect → Copy command**.
  Run it in any folder on the other computer and leave it running.
  Use [**Reconnect**](docs/setup.md#reconnect-without-installing)
  if `tether-term` is already installed.
- **Automatic reconnection.** [Enable the SSH manager](docs/setup.md#enable-the-ssh-manager)
  on the Tether host and SSH on the other computer. Choose **Add computer →
  Keep connected**, enter an address the host can reach and choose **Show command**.
  Run the command on the other computer. Copy its `tether1` line before
  closing the terminal, paste it into Tether and choose **Connect**.
  See [pairing and removal](docs/rooms.md#keep-a-computer-connected)
  or [manual SSH](docs/rooms.md#reach-a-computer-over-ssh).

## Upgrading

For a uv tool install, run `tether update`. If `tether` crashes about a
missing `web` folder, [repair it once](docs/setup.md#repair-an-install-that-crashes-on-start).
In a checkout, run `git pull && uv sync`.

Legacy Chat, Taps and routine execution are off by default. History and queued
tasks are preserved. Read the [migration guide](docs/terminal-migration.md)
before opting back in. The legacy shell routine can execute message text
as commands, including messages queued while it was offline.

[Setup and troubleshooting](docs/setup.md) · [Managing rooms](docs/rooms.md#manage-a-room) ·
[Create rooms from a CLI](docs/mcp.md) · [MCP read access](docs/mcp.md#let-a-client-read-rooms) ·
[Architecture](specs.md) · [Routine protocol](ROUTINE_PROTOCOL.md) · [Technology choices](docs/tech-stack.md)
