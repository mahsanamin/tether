# Needs input

The **Needs input** badge counts pending **Room questions** and **Git
editor prompts** together. Each heading shows its own count. An empty
list means the connected sources have no pending questions to report.
Never enter credentials or other secrets here.

## Room questions

In an open room, a Codex or Claude chat agent can start its final reply
with `[NEEDS_INPUT]` followed by a question. Ordinary questions stay in
chat. A run still waiting for its result does not count. Tether never
looks for questions in terminal output or collects permission requests.

Answer in the room or in **Needs input**. Both boxes share a draft in
this browser tab. A reply resumes that agent and becomes part of the
conversation. Tether checks the question identifier before dispatch, so
an old card cannot answer a newer question.

## Git commits

Check **Git editor reporting** on **Needs input** or expand **Which
questions appear in Needs input?** in **Sessions**. The count covers
connected computers. **Off** means the connector has no active editor
monitor. **Checking** means its first session report is pending.
**No status** means Tether cannot verify coverage. While disconnected,
the page cannot confirm which prompts are still open.

Reporting requires a direct connector with `--input-socket` and a commit
using Tether's editor. Enabling the socket leaves other Git commands and
programs alone. SSH pairing alone does not enable reporting.

Opt in on each trusted computer. Use a protected Tether connection and a unique machine name. Anyone with UI access can answer a public prompt. The local socket trusts processes running as your user.

From the Tether checkout, start one connector on that machine.

```sh
mkdir -m 700 "$HOME/.tether-input"
uv run tether-term --machine desk --input-socket "$HOME/.tether-input/git.sock"
```

For a remote server add the usual `--url` argument. Use a private directory owned by your user. The connector recovers a stale socket after a restart and refuses to replace a live one.

From the Zellij pane with the staged changes, point the following command at the absolute path of that checkout's virtual environment. This opts in **one commit**. Review the staged changes first.

```sh
TETHER_INPUT_SOCKET="$HOME/.tether-input/git.sock" \
GIT_EDITOR='"/absolute/path/to/tether/.venv/bin/python" -I -m cli.git_editor' \
git commit
```

Choose **Write subject** or **Cancel**. Writing a subject replaces the entire prepared message with one public line of up to 200 printable characters. Git saves it in repository history. Never enter secrets. Avoid this mode for amendments, templates and merge messages. Git still runs its own checks and hooks. A cleared card means the question ended, not that the commit succeeded.

To keep a prepared message local, use the same environment with `TETHER_PRIVATE=1 git commit --edit -m "Prepared subject"`. Only a generic live-only card appears. In the terminal press a key, then type `keep` and Enter to retain the prepared message. Any other line cancels. No prepared message, repository data or typed confirmation enters the card.

## Limits

- Only this editor reports prompts. Idle shells, printed questions, other tools and password prompts are unmonitored. Open their session manually.
- **Open live** opens the named session view-only. Zellij attach cannot target a pane on the tested version. Select the pane marked with the matching number before typing. Direct replies go to the waiting editor even when another pane is focused.
- Pressing a key at the desk takes the question off Tether and resumes locally. Losing the connector also returns control locally. A browser reconnect receives the current snapshot. Tether never retries an answer.
- Machine, session and pane come from the connector and Zellij environment. Renamed sessions and nested multiplexers with stale environment variables are unsupported. Up to 64 questions per connector are tracked.

## Wire format

One local socket per question. The editor sends a JSON line with session, pane and kind (`commit`, `subject` or `private`). The connector assigns a fresh generation and sends a full `term_prompts` snapshot. The relay includes prompts and monitoring availability in each machine in `term_machines` and the welcome message. Both sides use fixed questions and choices. A `term_answer` carries one machine, session, pane, generation and answer. The connector writes one validated JSON string to that socket. EOF or the session leaving the live list withdraws the question. Terminal bytes, chat history and keystrokes are separate from this protocol.
