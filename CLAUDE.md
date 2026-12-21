# CLAUDE.md: tether

Read this first, every session, before any work.

## What tether is

Tether is a self-hosted workspace for named coding agents and live Zellij
terminals. In [Rooms](docs/rooms.md), the user selects one agent or starts a
message with its @name. The selected provider can receive recent room history,
including messages from other agents. Terminal access works independently.
In the optional legacy workflow, external routines interpret and execute tasks.

## The non-negotiable guardrail

> Who chose the agent, who allowed the project, and where does the process run?

The server stores room state and relays turns and terminal streams. It never
launches processes, runs an LLM or infers intent. Only the connector may launch
Codex CLI or Claude Code for a turn, on a project its owner explicitly allowed
with `--project`, using the fixed argument lists in [room_runner.py](cli/room_runner.py).
Never send chat to a shell or linked terminal. Pass prompts on CLI stdin.

No embedded agent loops, learned memory or chat-platform bridges. The private
web client is the only UI. The only permitted internal model is optional voice
transcription, a media transform with browser transcription by default.
See [architecture guardrails](docs/ai-rules/01-guardrails.md) and `specs.md`
sections 14 and 15.

## How to work

1. Read in order: this file, `README.md`, `specs.md`, `docs/tech-stack.md`, then
   `docs/ai-rules/` (its `README.md` first).
2. Do only the explicitly assigned task. Without an assignment, take only the
   first unchecked task if one exists in [the history](task-sequence.md).
   If none exists, stop and ask for a task.
3. Build within the stack in `docs/tech-stack.md`. Do not add a dependency or tool
   that is not listed there without updating `docs/tech-stack.md` first.
4. Meet every acceptance criterion in the assignment or task. Prove it with a
   test in `tests/` when you can.
5. Follow the assignment's verification and handoff instructions. For a normal
   commit, run the checks in [the process rules](docs/ai-rules/00-process.md)
   and check off the task only if it has a box.
6. If a needed decision is not written down, stop and raise it. No scope creep.

The `tether-build` skill runs this loop for you. The `tether-guardrail-reviewer`
subagent checks a change against the guardrail and the stack before you commit.

## Stack in one line

Native Python 3.12+ run with `uv` (no Docker), FastAPI + Starlette WebSockets,
SQLite via `aiosqlite` (WAL), attachments on disk at real host paths, a buildless
vanilla-JS frontend (MediaRecorder for voice notes), **no LLM in tether**, kept
alive by `launchd`, reached over Tailscale or a reverse proxy. Authority:
`docs/tech-stack.md`.

## Doc roles (keep them honest)

- `README.md`: what and why (narrative, stable).
- `specs.md`: the design (architecture, protocol, data model, guardrails). Not a
  build spec to execute top to bottom.
- `docs/rooms.md` covers Rooms setup, permissions and turn behavior.
- `task-sequence.md` records milestone history. Explicit assignments take priority.
- `docs/tech-stack.md`: the only allow-list of technologies.
- `docs/ai-rules/`: the exact coding rules, scoped per layer.

If work changes the design, update `specs.md`; if it changes the stack, update
`docs/tech-stack.md`. The docs must always match reality.

## Writing style

No em dashes or en dashes anywhere (code, comments, docs, commits). Use commas,
colons, parentheses, or hyphens.
