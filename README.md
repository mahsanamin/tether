# Tether

**A private coding room for your agents and terminals.**

Open a room for a project, ask a coding agent to review a change, then
bring in a second agent for another opinion. Each agent works on the
computer and in the folder you choose. From your phone or laptop you can
reply to questions, watch a run, or open a live Zellij terminal.

Tether is self-hosted for one trusted operator. You bring the computers
and signed-in coding tools. Terminal access works without an AI account.

## Try it on one Mac

Install [uv](https://docs.astral.sh/uv/) and [Zellij](https://zellij.dev/).
For Rooms, install and sign in to a current Codex CLI or Claude Code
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

1. Open [Tether locally](http://127.0.0.1:4444). Choose **New room** and name it.
2. Choose **Add agent**, call it `reader`, select **studio** and **app**, and leave permission on **Read only**.
3. Send `@reader What does this project do? Read the README first.`
4. Add a second agent or continue the conversation. Each message goes to one agent. Recent room history goes with it.

Use **Needs input** to answer flagged agent questions and [Git editor prompts](docs/needs-input.md).
Use **View progress** during a run to watch the agent. For an interactive
shell, start `zellij --session demo` on the computer, then open it under
**Terminals** or in the room's agent panel. Enable typing to send keys.
Detach to leave it running.

## Add another computer

Open **Machines** for setup. Run a connector there, or use a verified SSH
host from the server computer. See [Rooms and SSH](docs/rooms.md) and
[private phone access](docs/setup.md).

**Protect every route with a private network or authenticated HTTPS proxy.**
Anyone with access can type as you and request agent edits. Project aliases
choose a working directory. They do not isolate an operating system account.

## Upgrading

The default server disables Chat, Taps and routine execution. It preserves
history and queued tasks. [Review the migration guide](docs/terminal-migration.md)
before opting back in. The legacy shell routine can execute message text as
commands, including messages queued while it was offline.

[Setup and troubleshooting](docs/setup.md) · [Architecture](specs.md) ·
[Routine protocol](ROUTINE_PROTOCOL.md) · [Technology choices](docs/tech-stack.md)
