# Agent options

A connector owner chooses which projects and Claude configurations to
offer. The browser can select only their aliases. Leave out `--project`
for terminal access alone, or omit `--claude-profile` to use the existing
Claude default.

```sh
uv run tether-term --machine studio --project app=/work/app \
  --project site=/work/site --claude-profile team=/config/claude-team

uv run tether-ssh user@host --machine lab --project app=/work/app \
  --claude-profile team=/config/claude-team
```

## Offer a Claude configuration

Use the native Claude Code binary and prepare the configuration directory
on the machine that runs Claude. For SSH, the remote connector checks
the remote directory. Upgrade both ends before passing the new flag.
The bridge rejects an unexpected machine, project list or profile alias.

- Repeat `--claude-profile NAME=/absolute/path` for up to 32 unique,
  case-sensitive aliases. Start with an ASCII letter or digit. Use up to
  32 letters, digits, dots, underscores or hyphens in total. Choose a
  public label because people with access to Tether can see it.
- Each directory must exist. A symbolic link in place of the directory is
  refused. Tether checks the resolved folder again before a turn and
  refuses a missing or redirected profile. Restore it or reconnect with
  the intended configuration. A named agent never switches to the default.
- Only the chosen Claude child gets that directory as `CLAUDE_CONFIG_DIR`.
  Named runs omit inherited `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`
  and `CLAUDE_CODE_OAUTH_TOKEN` overrides. Default runs keep their existing
  environment. Separate configurations still run under the connector's OS user.

## Read the machine list

`providers` is the list of enabled providers. A turn also requires a
listed project. `provider_status` has one entry each for `codex` and
`claude`, for example `{"code":"available","version":"2.1.3"}`.
The version is optional. A successful flag check says nothing about
login, model access or whether a turn will succeed.

| Code | What to check on the execution host |
|---|---|
| `available` | The CLI advertises the required flags. Check sign-in separately. |
| `disabled` | The name is not in the connector's `TETHER_PROVIDERS` list. The owner can add it, with commas and no spaces, and restart the connector. A paired computer also has a [saved list](rooms.md#connect-a-project). |
| `no_projects` | Restart with at least one trusted `--project` alias. |
| `missing_zellij` | Install Zellij or specify its path with `--zellij`. |
| `missing_cli` | Put the CLI on the connector's PATH. |
| `unsupported_cli` | Update the CLI or replace an unsupported wrapper with a supported installation. |
| `unknown` | Check for an older connector or a failed probe. |

Discovery uses fixed help and version arguments at startup. It skips
disabled providers and runs no provider checks without projects or
Zellij. Only numeric versions with three components of one to six digits
are published. The machine list carries names in `claude_profiles` only
when native Claude and named profiles are available.

## Choose an agent

For chat agents these fields are optional on `room_create.agent` and
`room_agent_add`. For terminal agents and optional pins, see
[Room tabs](room-records.md#room-tabs).
They also apply to the owner's `room_agent_request_approve.agent`, where
the owner must explicitly supply `permission`.
They persist in the room snapshot. Omitted fields on older agents use
the same defaults.

| Field | Allowed values |
|---|---|
| `claude_profile` | Empty for the default or a listed alias for Claude only. |
| `model` | Empty or up to 128 characters matching `[A-Za-z0-9][A-Za-z0-9_.:/-]*`. Claude also accepts a final literal `[1m]` within the limit. |
| `permission` | `read-only` by default, or explicit `workspace-write`. |
| `role` | Empty or a single line of up to 240 printable characters. |
| `icon` | Empty, `bot`, `code`, `search`, `shield`, `bug`, `pen`, `terminal`, `spark`, `flask` or `layers`. |
| `color` | Empty or omitted for Auto, or one of `blue`, `orange`, `teal`, `purple`, `rose` and `gold`. |
| `start_from` | `recent` by default, `latest` for messages after the agent joins, or a retained message ID in this room to start with that message. |

Check for `room_agent_identity` in the [owner feature list](room-records.md#discover-support)
before sending `color` or the `flask` and `layers` icons. These are local
presentation choices. Automatic colors use the provider and case-insensitive
name, independent of room ID, agent ID and list position. A trait fills in
the existing `role` and `icon` fields in the browser. It has no protocol field.
Icons and colors stay out of messages, connector requests and prompts.

All history choices stay within the 12 most recent messages, up to 2,000
characters each. A starting message can age out of that window. A duplicate
uses a new add request, so `latest` starts at duplication. A resumed session
can also retain its own provider transcript.

A nonempty role, named profile or bracketed model requires
`agent_options: true` on the live connector. A missing capability gives
`connector_upgrade`. A removed alias gives `profile_unavailable`.
The server rechecks the selection before sending or resuming. Only
`room_send` and `room_answer` start turns. Role and history travel on
stdin as untrusted reference text. Neither changes permissions.

Send `room_agent_update` with a fresh `request_id`, `room_id`, `agent_id`
and a change to `role`, `icon`, `color` or the optional tab pin. A pin change
can accompany the other edits. Omitted fields stay unchanged.
Empty strings clear those fields.
With `room_agent_appearance`, a change containing only `icon` and/or
`color` works on terminal agents and during a turn. A managed agent
can prefix its own final reply with a line like
`[APPEARANCE] {"icon":"search","color":"teal"}` followed by a newline
and a nonempty reply or question. The connector checks the fields, and
the relay validates the active run and the cosmetic fields again. A
malformed prefix remains reply text. Role and pin changes still require
an idle agent or the server returns `agent_not_idle`. Invalid
choices give `invalid_role`, `invalid_icon`, `invalid_color`, `invalid_profile`,
`invalid_start_from` or `invalid_model`. Show the returned
`room_error.message` to the user. Replaying a request ID returns the
original receipt, including an error.

## Last reply usage

The connector can include `usage` on the final `room_event` for a reply
or question. It reads only the selected CLI's Codex `turn.completed` or
successful Claude Code `result`. Both peers keep the following optional
measurements. Counts are integers from 0 to 1,000,000,000 tokens per
field. Missing or invalid fields stay absent. Keep zeroes and display
the provider's counts separately.

| Provider | Fields |
|---|---|
| Both | `input_tokens`, `output_tokens` |
| Codex | `cached_input_tokens` and `reasoning_output_tokens` are details of input and output respectively. Do not add them again. |
| Claude | `cache_read_input_tokens`, `cache_creation_input_tokens` and the optional `cache_creation` breakdown by `ephemeral_5m_input_tokens` and `ephemeral_1h_input_tokens` |
| Claude | `estimated_cost_usd` is the CLI's `total_cost_usd` estimate in US dollars for a fresh invocation. Accept finite numbers from 0 to 1,000,000. Omit resumed totals because their scope can be ambiguous. |

Only the owner snapshot shows this reading on the managed agent. Its
`message_id` and `at` identify the last accepted reply and its server
time in ISO 8601 UTC, even if the message later leaves the history window.
Starting, stopping or failing a run leaves the last reply unchanged.
The next accepted reply replaces the reading or clears it when no valid
measurement is available. A new agent starts without one, even when
reusing a name. Tether does not track account balances or invoices.
