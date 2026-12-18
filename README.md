# Tether

**Pick up a running terminal from your phone.**

You left a build running at your desk. Halfway through, it asks a question.
Open Tether, choose the machine and session, and tap **Type** to answer.
Close the view and the build keeps running in the same terminal.

Tether is a private, self-hosted control panel for live Zellij sessions and
remote tasks. One browser shows sessions across your connected computers.
A shell, a test runner or a coding agent can be waiting at the other end.
You can use Tether without an AI account.

| What you want to do | Where to go |
| --- | --- |
| Check a running job or answer a prompt | **Terminals** opens the actual session, view-only until you enable typing. |
| Start a separate task and keep the reply | **Chat** sends a message to a program you run, called a routine. |
| Repeat a task without retyping it | **Taps** save a message as a button, with optional fields to fill in. |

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

1. Open [Tether locally](http://127.0.0.1:4444). It starts on **Chats**.
   Choose **Terminals** in the sidebar. On a small screen, open **☰** first.
2. Under **studio**, open your live session. You should see the same output
   as at your desk. A notice about no routine listening applies only to Chat.
3. In a demo session at a shell prompt, tap **Type**, enter `pwd` and press
   Enter. Check the desktop terminal for the same result. Close the browser
   view and reopen the session to see where you left off.

Keep both processes running. [Connect your phone or another computer](docs/setup.md)
through a private HTTPS proxy. Restrict access to the entire service.
**Anyone with terminal access can type as you.** The optional shared token
leaves some HTTP routes, including history and uploads, unprotected.

## When you want to start a task

**The macOS installer starts a shell routine that executes every nonempty
Chat message as a command under your account.** The foreground setup above
starts only the server and terminal connector. Use the
[background installer](docs/setup.md#run-in-the-background-on-macos) only
if you want remote shell commands.

Check **More → Status page** before sending anything. The first routine to
claim a task handles it, even if it connects later. Choosing a terminal
doesn't direct Chat or Taps to that machine.

- **Test delivery** with the [reference routine](ROUTINE_PROTOCOL.md#what-answers-chat).
  Send `hello` and look for the echo.
- **Save a shortcut** with the [shell routine](ROUTINE_PROTOCOL.md#running-commands-from-the-chat-the-shell-routine).
  Choose **Add a tap**, name it **Disk space**, enter `df -h` in the full
  command box and choose **Save tap**. A tap without fields sends immediately.
  With fields, review the preview and tap **Run**.
- **Start a new session** with [start-work](ROUTINE_PROTOCOL.md#launch-a-task-in-zellij)
  and a launcher you supply. Open the named session in **Terminals** to
  follow the work or answer questions there.

[Setup and troubleshooting](docs/setup.md) · [Architecture](specs.md) ·
[Routine protocol](ROUTINE_PROTOCOL.md) · [Technology choices](docs/tech-stack.md)
