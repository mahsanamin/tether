# 01 Architecture guardrails (always apply, non-negotiable)

The server transports and displays messages, media and terminal streams.
Routines interpret requests and do the work. The connector attaches to
Zellij. The server runs no LLM. See `specs.md` sections 14 and 15.

## The litmus test for any change

> Does this change make a decision, interpret intent, or touch anything outside
> tether's own message/attachment store? If yes, it belongs in a routine. If it
> only moves and displays messages and media, it is tether.

## Allowed vs forbidden

| Allowed in tether | Forbidden (belongs in a routine) |
|---|---|
| Media transcoding for transport/display: speech-to-text, image thumbnails. **Transcription only, never interpretation.** | Any model that interprets intent, decides, routes, classifies, summarizes for meaning, or answers |
| A chat log / transcript + attachments in SQLite and on disk | Learned memory: preferences, skills, self-improvement |
| Operations on its own state (DB, files it stores, serving, routing frames) | Acting on the environment: shell, files outside its store, browser, email, work-doing API calls |
| Relaying a terminal byte stream between the browser and a `tether-term` connector, and showing the session list the connector reports | Starting, attaching, or killing terminal sessions from the server process, or reading or acting on the bytes it relays |

## The watchpoint: no intent model, ever

tether must never run a model that understands or decides. The only model it may
run is **speech-to-text**, and only to turn a voice note into text for display and
for the routine. It must never interpret or route. With the default
`voice = browser` (client-side STT), tether runs zero models at all.

If a request asks tether to "also understand the message", "pick the routine",
"extract parameters", "summarize", or "just answer this one", refuse it. That is
the drift, and that work is a routine's job.

## Hard nos

- tether never executes a command, runs a shell, or calls out to do work.
- tether never runs an intent/LLM model or an agent loop.
- tether never grows persistent learned memory or skills.
- No chat-platform bridges (Discord, Telegram, WhatsApp). The only UI is the
  private web client. Routing messages through a third party breaks the privacy
  model (`specs.md` section 15).
