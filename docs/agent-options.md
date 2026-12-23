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
| `disabled` | Check the connector's comma-separated `TETHER_PROVIDERS` list. |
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

These fields are optional on `room_create.agent` and `room_agent_add`.
They persist in the room snapshot. Omitted fields on older agents use
the same defaults.

| Field | Allowed values |
|---|---|
| `claude_profile` | Empty for the default or a listed alias for Claude only. |
| `model` | Empty or up to 128 characters matching `[A-Za-z0-9][A-Za-z0-9_.:/-]*`. Claude also accepts a final literal `[1m]` within the limit. |
| `permission` | `read-only` by default, or explicit `workspace-write`. |
| `role` | Empty or a single line of up to 240 printable characters. |
| `icon` | Empty, `bot`, `code`, `search`, `shield`, `bug`, `pen`, `terminal` or `spark`. |
| `start_from` | `recent` by default, `latest` for messages after the agent joins, or a retained message ID in this room to start with that message. |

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
and at least one of `role` and `icon`. Empty strings clear those fields.
The agent must be idle or the server returns `agent_not_idle`. Invalid
choices give `invalid_role`, `invalid_icon`, `invalid_profile`,
`invalid_start_from` or `invalid_model`. Show the returned
`room_error.message` to the user. Replaying a request ID returns the
original receipt, including an error.
