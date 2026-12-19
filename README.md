# Tether

**Pick up a running terminal from your phone.**

Open Tether to see your Zellij sessions across computers. Check a build,
enable typing to answer a prompt, then detach. The process keeps running
at your desk. Sessions open view-only. No AI account is required.

**Needs input** shows questions from the [optional Git editor](docs/needs-input.md).
For other tools, open the live session to read and answer prompts.

## Try it on one Mac

You need [uv](https://docs.astral.sh/uv/), [Zellij](https://zellij.dev/) and
a checkout of this repo. Start with a live Zellij session. If you need one,
run `zellij --session demo` in a separate terminal and leave it open.

From the checkout, start the server on loopback.

```sh
uv sync
uv run tether
```

In another terminal, from the same checkout and as the same user, start
the connector that lists and opens your sessions.

```sh
uv run tether-term --machine studio
```

1. Open [Tether locally](http://127.0.0.1:4444). Look under **studio**.
2. Choose the demo session. Check that you can see the output from your desk.
3. At a shell prompt, select **Enable typing**, enter `pwd` and press Enter.
   Choose **Detach** and reopen the session. Typing starts off again.

Keep both processes running. Use **Connect a computer** to add another host.
[Set up phone access](docs/setup.md) through a private HTTPS proxy.
Restrict the entire service to trusted users. Anyone with terminal access
can type as you.

## Upgrading

The default server disables Chat, Taps and routine execution. It preserves
history and queued tasks. [Review the migration guide](docs/terminal-migration.md)
before opting back in. The legacy shell routine can execute message text as
commands, including messages queued while it was offline.

[Setup and troubleshooting](docs/setup.md) · [Architecture](specs.md) ·
[Routine protocol](ROUTINE_PROTOCOL.md) · [Technology choices](docs/tech-stack.md)
