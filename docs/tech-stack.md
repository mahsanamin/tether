# tether: Tech Stack

The pinned, authoritative list of technologies for tether. The rules in
`docs/ai-rules/` apply only to what is listed here. Do not introduce a dependency
or tool that is not on this list without first updating this file and saying why.

The server stores rooms and relays turns and terminal streams. Connectors
launch opted-in coding CLIs. Legacy routines are optional.

## Decided

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.12+ | Strong async + WebSocket story; same machine as the routines |
| Runtime / packaging | `uv` | Fast, locked, reproducible installs; one-command run; no container |
| Web + realtime | FastAPI + Starlette WebSockets | First-class native WebSockets, HTTP, and static serving in one process |
| ASGI server | `uvicorn` | Standard FastAPI server |
| Storage | SQLite via `aiosqlite`, WAL mode | Single-file, zero-admin, survives restarts; WAL for concurrent writes |
| Attachments | Files on the local disk + metadata rows in SQLite | Real host paths a native routine can open directly (no container translation) |
| Photo processing | Pillow | Validate and orient still images, resize, flatten transparency and choose the smaller of a clean PNG and a single quality-60 JPEG encode. |
| Frontend | Buildless: HTML + vanilla JS (ES modules) + CSS | No npm, no build step; one WebSocket; light and swappable later |
| Rooms | SQLite, WebSockets, Codex CLI or Claude Code | Keep provider credentials and execution on the chosen computer |
| Running session invitations | Native `/bin/ps`, Claude Code peer v1 and the Codex app server over local Unix sockets | Verify an existing process or loaded thread and deliver one fixed invitation without terminal input, provider launches or new dependencies. |
| [External room tools](mcp.md) | Local `tether-mcp` stdio adapter and `tether-room` CLI (Python stdlib and `websockets`) | Create rooms and read explicitly selected rooms through the UI socket without a new listener |
| Remote connector | OpenSSH with verified host keys, including `ssh-keygen` for optional pairing | A separate connector can create a dedicated Ed25519 identity per computer. The web server never handles SSH private keys. |
| Terminal view | `xterm.js` 5.5 + fit addon, vendored as plain files in `web/vendor/xterm/` | Draws a real terminal in the browser for the Terminals view; vendored so there is still no npm and no build step |
| Dedicated agent tabs | Optional local `a_c_zellij_tab` with unfocused launcher support | Creates one named, view-only progress tab inside an existing verified Zellij session. Requires tab creation permission. Other connectors keep temporary progress displays. |
| Terminal connector | `tether-term` CLI (stdlib `pty`, `asyncio` Unix sockets and `websockets`) | Lists Zellij sessions, attaches whole sessions and verifies focused tab access over local, version-specific Zellij IPC. The server only relays bytes |
| Voice capture | Browser `MediaRecorder` API | Record voice notes client-side, no server dependency |
| Voice transcription | Web Speech API (default, client-side) or `faster-whisper` native (optional extra: `uv sync --extra whisper`) | A media transform (audio to text), never intent. Default keeps tether model-free and the default install small |
| Config | YAML (`pyyaml`) + environment variables | One `config.yaml`; optional shared token; `TETHER_HOST`/`TETHER_PORT` overrides |
| Always-on | `launchd` user agent (macOS) | Native autostart + restart; lighter than a daemonized container |
| Reachability | Private reverse proxy or Tailscale | Tether binds `127.0.0.1`. Optional [Serve login](setup.md#sign-in-with-tailscale-serve) checks the device account before HTTP or WebSocket routing. |
| Routine bridge | `tether-connect` CLI + `websockets` client | Lets a routine use plain verbs instead of speaking the protocol |
| Tests | `pytest` + `httpx` / `websockets` test clients | Async-friendly, drives the real WS and upload paths |
| Lint + format | `ruff` | One tool for both; fast |

## No LLM in tether (decided)

The server leaves message interpretation to routines. Optional Whisper
transcribes audio. Browser speech recognition is the default.

## Native deployment

Run the server and optional clients with uv. The macOS installer renders
launchd user agents using the checkout path. A `uv tool` install ships the UI
in the wheel and keeps its config, database and uploads in `~/.tether`. A routine on the server host
can use local attachment paths. Other machines need network access to
the server and use attachment URLs.

## Explicitly not used

- **Any LLM library / model call inside tether** (see above). No `litellm`, no
  normalizer.
- **Docker / docker-compose** (see above).
- **Node / npm / a frontend build step** (frontend stays buildless).
- **Socket.IO** (native WebSockets are enough).
- **Redis, Postgres, or any message broker** (SQLite + the in-process hub suffice).
- **An ORM** (small, explicit SQL via `aiosqlite`).
- **Chat-platform SDKs** (Discord/Telegram/WhatsApp): rejected for privacy; the
  client is ours.
