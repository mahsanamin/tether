# tether routine protocol

These routines require [legacy mode](docs/terminal-migration.md). Fresh installs disable them.

How a routine talks to tether. tether is a pure bridge: it hands you the raw user
message + recent context, you do the work, you send a reply. tether runs no LLM
and never interprets the message.

The easy path is the **`tether-connect`** CLI (see below). This document is the
underlying contract if you want to speak it directly.

## What answers Chat?

Check the server's [local status](http://127.0.0.1:4444/api/status) for
`connected_routines`. **Routine ready** means a listener is connected.
The example prompts in the interface do not tell you what it can do.

| Routine | What it does |
| --- | --- |
| `reference` | Echoes a message to test delivery. |
| `shell` | Runs each message in a fresh shell. Try `pwd` for the working directory. A previous `cd` does not carry over. |
| `start-work` | Hands a prompt to a launcher you supply. With Zellij it reports the session name. Open that session in Terminals to follow the work. |

**Choose one routine for a given workflow.** Tasks go to the first routine
that claims them. Opening a terminal does not direct messages to that machine.
Pending messages can run when a routine connects later. Check the queue before
switching to a shell. Taps use the same delivery path.

On a fresh server with no other routine, test delivery in another terminal.

```sh
uv run python routines/reference_routine.py
```

Send `hello` and look for the echo. Stop the reference routine with Ctrl-C
when finished. To launch a coding tool instead, see the
[launcher instructions](#launch-a-task-in-zellij). A launch
confirmation only tells you the session started. A conversational assistant
requires a separate routine that handles follow-up messages.

Voice notes use browser speech recognition by default when available.
Transcribed text can become a shell command. A routine must support attachments
to use uploaded files. Local Whisper is optional (`uv sync --extra whisper`,
`voice.provider: whisper`).

## Connection

Connect a WebSocket to `ws://<host>:4444/ws/routine` (use `wss://` behind TLS).
Every frame is JSON with this envelope:

```json
{ "type": "<type>", "id": "<uuid>", "session_id": "<id|null>", "ts": "<iso8601>", "payload": { } }
```

Only `type` and `payload` matter for routines; `id`/`ts`/`session_id` are
informational.

When authentication is enabled, include `token` in **every** routine payload.
The CLI reads `TETHER_TOKEN` or the configured server token. A successful
claim grants the task to one worker. All registered workers can receive the
offer, including its contents. Only connect trusted routines.

## Routine -> server

| type | payload | meaning |
|---|---|---|
| `register` | `{ routine_id, name, capabilities[], commands[]? }` | announce yourself; you then receive task pushes and a replay of any waiting tasks. Optional `commands[]` is a list of command names you can run (files + shell functions + aliases), shown in the `/c` picker |
| `claim` | `{ task_id }` | take ownership of a task |
| `reply` | `{ task_id, content }` | send a reply into the task's session (may be sent more than once to stream) |
| `status` | `{ task_id, state }` | `state` is `completed` or `failed` (add `reason` on failure; it shows in the chat) |
| `heartbeat` | `{}` | liveness (optional) |

## Server -> routine

| type | payload | meaning |
|---|---|---|
| `registered` | `{ ok, since }` | registration accepted |
| `task_available` | `{ task_id, session_id, text, attachments[], context[] }` | a task to claim: the raw message, its media, and recent session history |
| `claim_result` | `{ task_id, granted }` | whether your claim won (another routine may have taken it) |
| `revoke` | `{ task_id, reason }` | the task was pulled back (cancelled, etc.) |

`attachments[]` entries are `{ id, kind, mime, url, path, transcript?, filename? }`.
`url` is for fetching. A routine on the same machine can open the real host
path in `path`. New Chat documents have `kind: "file"`, a safe display
`filename` and MIME type `application/octet-stream`. Treat their bytes and
names as untrusted. Room notes and terminal uploads never enter this list.

## The easy path: tether-connect

Use `uv run tether-connect` from the checkout, or activate its environment first.

```bash
tether-connect next                  # block until a task, claim it, print JSON
tether-connect reply <task_id> TEXT  # send a reply into the session
tether-connect done <task_id>        # mark completed
tether-connect fail <task_id> WHY    # mark failed (surfaces in the chat)
```

A routine can process one task at a time.

1. `task=$(tether-connect next)` and parse the JSON (`task_id`, `text`, `context`).
2. Process the text, attachments and context your routine supports.
3. `tether-connect reply "$task_id" "<result>"` then `tether-connect done "$task_id"`.

See `routines/reference_routine.py` for a minimal working example (it just
echoes the text to confirm delivery).

## Running commands from the chat (the shell routine)

**This grants command execution as your account.** Only connect the shell
to a private server with trusted users. Review pending tasks first. Choose
one of these commands. A prefix can prevent mistakes but cannot restrict access.

```bash
uv run python routines/shell_routine.py            # every message is run as a command
uv run python routines/shell_routine.py --prefix '$ '   # only messages starting with '$ '
```

Then typing `echo hello && whoami` in the chat returns the output in a code
block, in the same thread.

Each message runs with a real terminal (pty) in a fresh shell (so `cd` does not
persist; use `cd /x && cmd`). Quick commands return their output. A command that
keeps running past the grace period detaches. Chat shows initial output only.
End a command with `&` to detach immediately.

## Launch a task in Zellij

Use this **instead of** the shell routine. Provide your own launcher on PATH
that accepts a working directory and a prompt as positional arguments.
The default name `claude-session` is an example wrapper you must supply.

```sh
uv run python routines/start_work.py --dir "$HOME/projects" --launcher claude-session
```

Choose an existing directory. A leading absolute directory in the message
overrides the default. With Zellij installed, look for the session named in
the reply under **Terminals** on the launcher machine. Run `tether-term`
there to make it visible. Without Zellij or with `--no-zellij`, the launcher
runs detached and the connector cannot display it. Each new task starts a
separate session. Chat does not forward follow-ups into that terminal.
