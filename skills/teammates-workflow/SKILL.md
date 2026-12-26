---
name: teammates-workflow
description: "Hermes Teammates: assign teammates, run Kanban card chains and approve Review"
---

# Working with Hermes Teammates

Use this when handing work to standing teammates: one-off runs, Kanban card chains, and Review approvals.
The operator defines the roster; pick a teammate by name and give it a goal without changing definitions,
budgets or permissions.

## 1. Teammates vs. `delegate_task`

- Use a **teammate** for standing roles (writer, reviewer, debugger, researcher); call `teammates_roster` first
  only if unsure who exists (an invalid teammate refuses to launch — tell the operator rather than retrying).
- **Role triggers:** non-trivial staged patch from developer_routine or developer_complex → reviewer blind review
  (`changes.diff` + criteria in `context`); controller-written code → reviewer_backup (`source_root` + `read_paths`);
  unknown failure/stack trace → debugger then `teammate_assign` with `fork_from_run_id` into developer_complex;
  multi-page public docs lookup → researcher with public brief only.
- **Controller split:** call `teammate_assign`, `teammate_wait`, `teammate_check` and `teammate_request_changes`
  directly from the main project chat (no babysitter sessions). Reserve `delegate_task` for noisy local scouting,
  isolated `git apply` replay, builds/tests, or executable blind checks.

## 2. Running & Monitoring Teammates

- **Supervised roster essentials:** supply `board`, `kanban_task`, `teammate`, `goal`, `time_limit_seconds`
  (180-300s read-only/1–3 files; 480-600s for 4+ files; max 900s) and `acceptance_check`. Prefer 1-4 files in
  `writable_paths` per card (each under 1 MiB) and stage every referenced file in `read_paths` or `context`
  (`context` up to 64,000 characters). AGY refuses out-of-scope reads: a freeform turn tolerates at most 5 out-of-scope read attempts, each of which must fail; a completed out-of-scope read, an out-of-scope edit or any miss in a fixed `edit_plan` fails the turn immediately. Codex requests fit 384 KiB, Bifrost 128 KiB. Check `changes.diff` and `staged/` independently; never silently
  retry, switch providers or promote edits.
- **Tool flow:**
  1. `teammate_assign(teammate, goal, context?)` returns a `run_id` immediately; add `wait_seconds` (up to 300)
     when waiting on one run now.
  2. `teammate_wait(run_ids=[...])` returns `done`, `pending` and `timed_out` (repeat in 300s chunks).
     `teammate_check(run_id)` inspects one run (pass `board` for cross-chat supervised runs; page with `offset`).
  3. `follow_up: true` passes a digest of earlier runs; `source_run_ids` (1-8
   finished runs from this conversation) passes their results.
  4. Report teammate findings, citations and verdicts word for word, keeping your own commentary separate.
  5. `teammate_message` steers a live run; `teammate_stop` cancels it.
- **Caps:** supervised runs share the profile's live-run cap (default 4) across chats, one worker per board/card;
  on `too_many_live_runs`, check `holders` and wait. Ordinary runs keep the conversation cap
  (default 4, queued runs included).

## 3. Kanban Chains, Routing & Notices

- `teammate_chain(steps=[{title, teammate, body?}, ...])` creates 1-8 linked cards in the teammates lane. Keep
  lane cards assigned to the lane (never to a teammate name: `kanban_task_not_in_lane`). Finished cards move to
  **Review**; dependents stay not ready (`kanban_task_not_ready`) until you verify `kanban_outcome` is `review`
  and approve with `kanban_complete`. Reopen Review cards with `teammate_request_changes(kanban_task=..., feedback=...)`;
  unblock failed cards with `kanban_unblock` before reassigning.
- Runs report applied `model`, `route` and `reasoning_effort` (plus any `unsupported` fields — do not retry).
- `teammates_roster` reports `push_completion`; `on` still requires Hermes' `allow_gateway_injection` consent,
  so use `teammate_wait` or `teammate_check` when waiting in-turn.

## Load on Demand (paths relative to skill root)

- Supervised AGY/Codex writer & reader payload rules, revisions, `fork_from_run_id`, research limits, and preview-only roles: `references/supervised-modes.md`
- Full Kanban chain walkthrough, `model`/`route`/`reasoning_effort` build compatibility, `push_completion` details, and worked example: `references/chains-and-routing.md`
