# 01 Architecture guardrails (always apply, non-negotiable)

The server stores state and relays messages, media and terminal streams.
In [Rooms](../rooms.md), users choose one named agent by selection or a leading
@name. Only the connector launches the selected coding CLI. In the optional
legacy workflow, external routines interpret requests and do the work.

## The litmus test for any change

> Can a message choose its own execution target through inferred intent, reach
> a shell, or bypass a project or permission check? Reject any such change.

## Allowed vs forbidden

| Allowed | Forbidden |
|---|---|
| Server storage, presentation and relay to the explicitly selected agent | Server process launches, command execution, shell access or model-based routing |
| Connector launches of Codex CLI or Claude Code for owner-approved `--project` aliases using the fixed argument lists in [room_runner.py](../../cli/room_runner.py) | Arbitrary commands, shell wrappers, chat-derived flags or paths, or bypassing provider restrictions |
| Connector reads of its own Codex and Claude Code account limits on request from the private UI, using the fixed commands in [quota.py](../../cli/quota.py), with no prompt and only numeric results relayed | Reading credential files, calling provider endpoints directly, spending or redeeming anything, changing login or config, or relaying account identities |
| Prompt data on CLI stdin, read-only by default with explicit workspace write opt-in | Sending chat to a shell or terminal, or treating a follow-up as permission approval |
| Connector-managed Zellij sessions and server relay of terminal bytes and session lists | Server attachment or session control, interpreting terminal bytes, or sending keys when linking a terminal |
| Chat history, room records and attachments in SQLite and on disk | Persistent learned memory, preferences, skills or self-improvement |
| Media transforms such as thumbnails and voice transcription | Interpreting, classifying, summarizing, routing or answering messages with an internal model |

## Room prompts and replies

The selected provider may receive recent room history from other agents, even
across machines. Keep it labeled as untrusted context. A completed reply may
start with one validated `[APPEARANCE]` line for that agent's own icon
and color only. It grants no permission. Only a leading `[NEEDS_INPUT]`
in the remaining reply flags a question. Never infer a request
from ordinary prose or detect shell prompts. An answer starts a follow-up turn.

## Hard limits

- No embedded LLM, agent loop, tool calling or intent inference. Only optional
  speech-to-text may run internally, solely for transcription. Browser voice
  transcription is the default.
- Outside the documented connector operations, Tether must not act on the
  environment, access files outside its store, control browsers, send email or
  call APIs to do work. Keep legacy task execution in external routines.
- No chat-platform bridges (Discord, Telegram, WhatsApp). The private web
  client is the only UI. See `specs.md` sections 14 and 15.
