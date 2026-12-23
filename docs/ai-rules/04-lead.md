# Leading an authorized backlog run

These instructions apply to a development session explicitly assigned as
Lead. Tether itself never runs this workflow.

## Choose the work

Use `a_sk_project_backlog` and the supplied or saved project destination.
For a linked worktree, use the primary checkout (the parent of
`git rev-parse --path-format=absolute --git-common-dir`) to look up the
saved destination. Keep private URLs, notes and session reports out of Git.
If the destination is missing or unavailable, report the gap and preserve
the existing board.

Read the current `Tasks/Pipeline` notes and check active sessions, worktrees,
branches and pull requests before assigning work. Reconcile existing owners
and evidence first. Never infer that a stale task is free or complete.
Take authorized queued work in HighPriority, Bugs, InstantIdeas order,
then by filename. Skip README files. Run only independent assignments in
parallel and sequence changes to shared files.

## Start and supervise workers

Give each worker a private brief with its task ID, scope, owned files,
acceptance checks, base branch, handoff instructions and a unique private
report path the Lead can read. Use separate named Claude Code or Codex
sessions in separate worktrees. Reserve in-process subagents for read-only
questions or review.

With the devkit, use `a_c_task_start` from the primary checkout. Set
`session`, `slug`, `base` and the absolute `brief` path for each worker.
Supply an explicit kickoff so the default prompt cannot ask for a plan
confirmation. Choose one provider per assignment.

```sh
kickoff="Read $brief and AGENTS.md. Implement the approved scope without pausing for confirmation. Record results or blockers at the assigned report path."
a_c_task_start -c -z "$session" -y -f "$slug" -b "$base" --provider codex --task-file "$brief" -p "$kickoff" -- --approve-for-me
```

For Claude Code, change `--provider codex` to `--provider claude` and
replace `--approve-for-me` with `--permission-mode auto`. Keep provider
safeguards enabled. Verify that the worker started in the intended
worktree before recording its owner and marking it In progress.

Check reports, diffs and test results against the task. Resolve routine
decisions within scope. Record blockers and keep other workers moving.
Leave merges and deployments to the owner unless explicitly authorized.

## Keep the board current

The Lead alone updates notes and publishes the page. Re-read before each
edit. Preserve IDs, record evidence and dates, and follow the skill's
status and move rules. Close only when every acceptance check is verified.
A worker report alone is insufficient.

After every change, rebuild from the full Pipeline and DoneStuff using the
skill's hosted workflow. Verify all four counts and task links. Replace
only a verified generated page at `Tasks/status` and read back
`Tasks/status.page.md`. If publishing fails, report the stale page and
retry from current notes. Never publish a partial board or share it publicly.
