---
name: tether-build
description: Implement one assigned Tether task in a worker session. Follow the pinned stack, acceptance criteria and handoff instructions.
---

# tether-build

The server stores state and relays turns and terminal bytes. It never starts
processes or runs an LLM. The user selects one named agent. Only the connector
may launch Codex CLI or Claude Code for an owner-approved project using the
fixed argument lists in `cli/room_runner.py`. Never send chat to a shell or
linked terminal. External routines handle only the opt-in legacy workflow.

## Procedure

1. **Load context (in order).** Read `AGENTS.md`, `README.md`, then `specs.md` for the area you
   are about to touch, `docs/tech-stack.md`, and the relevant files in
   `docs/ai-rules/` (always `00-process.md` and `01-guardrails.md`, plus
   `02-python-backend.md` or `03-frontend.md` for the layer).

2. **Check the assignment.** Work on the assigned task only, even if it has
   no checkbox. If none is assigned, report the gap and stop. Leave backlog
   selection and page updates to the Lead. For Rooms, read `docs/rooms.md`.

3. **Restate acceptance.** Write out the assignment or task criteria as your definition
   of done before coding. Proceed without another confirmation for approved
   work. Report unresolved scope to the Lead and continue independent work.

4. **Implement within the stack.** Build only with what is in `docs/tech-stack.md`.
   To add any dependency, update `docs/tech-stack.md` first with a one-line reason.
   Match the envelope, message types, and data model in `specs.md` sections 5 and
   6 exactly. Apply the connector restrictions in `01-guardrails.md`.

5. **Prove it.** Add or update a test in `tests/` that maps to the acceptance,
   when feasible. Follow assigned verification instructions. Before committing, run `uv run ruff format .`, `uv run ruff check .`, and
   `uv run pytest`. All must be clean.

6. **Verify against the guardrail.** Before committing, run the
   `tether-guardrail-reviewer` subagent on the change (or self-check with the
   litmus test). Resolve any flagged issue.

7. **Close out.** Follow the assigned handoff instructions, including limits on
   commits and merges. Check off an existing task only after acceptance passes.
   Update `specs.md` or `docs/tech-stack.md` if the design or stack changed.
   Report the change, verification results and any gaps.

## Rules of the road

- One task at a time. Acceptance is the gate.
- No em dashes or en dashes in code, comments, or docs.
- Reject inferred routing, embedded agent loops and learned memory.
