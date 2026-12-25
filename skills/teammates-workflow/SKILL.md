---
name: teammates-workflow
description: "Hermes Teammates: assign teammates, run Kanban card chains and approve Review"
---

# Working with Hermes Teammates

Use this when you hand work to the operator's teammates: one-off runs, a chain of Kanban cards, approving or
sending back a card in Review, or deciding whether a teammate's model, route or reasoning effort applies.
The operator defines the roster. You pick a teammate by name and give it a goal; you never change a teammate's
definition, budgets or permissions yourself.

## 1. Teammates or `delegate_task`

- Use a **teammate** when the work fits a standing role (a reviewer, a researcher, a writer): its instructions,
  toolsets and model come from settings, every run is kept in the ledger, and lane cards go to Review.
- Call `teammates_roster` first if you are unsure who exists. It lists each teammate, the host features, this
  conversation's recent runs and open lane cards. An invalid teammate (the roster shows why) refuses to launch;
  tell the operator rather than retrying.

### Role triggers

- Non-trivial staged patch from developer_routine or developer_complex: ask reviewer for a blind review. Pass `changes.diff` contents and acceptance criteria in `context`.
- Code written directly by the controller: ask reviewer_backup for a cross-family blind review. Pass `source_root` and `read_paths`.
- Unknown failure or stack trace: have debugger trace it, then use `teammate_assign` with `fork_from_run_id` for a warm handoff to developer_complex.
- Multi-page public API or docs lookup: dispatch researcher with a public brief only to conserve controller context and quota.

### Controller vs. sub-session split

- Call `teammate_assign`, `teammate_wait`, `teammate_check` and `teammate_request_changes` directly from the
  main project chat. Never start a separate session to babysit a teammate.
- Reserve `delegate_task` for noisy local work teammates cannot run: scout the repo to pick `read_paths` and
  `writable_paths` before dispatch, replay `git apply` in isolation after Review, run builds and test suites,
  or perform blind verification by executing the code.

## 2. One-off runs

For an automatic AGY or Codex role, send the full scoped assignment or revision directly. Include the
board, card, teammate, goal, time limit, acceptance check and role-specific scope. Revisions also need
feedback. Do not ask the user to approve the run. The client handles permission callbacks according
to the scope. `preview: true` is a dry run, not a required step. The generic one-off examples below
are for ordinary roles.

For the supervised roster the card is a claim and handoff target, **not** an automatic prompt.
Supply `board`, `kanban_task`, `teammate`, `goal`, `time_limit_seconds` and `acceptance_check`.
Use separate cards for authorized parallel assignments. Never silently retry, change providers or promote edits.
Set `time_limit_seconds` to 180-300s for read-only work or small routine edits (1–3 files). For large edits
(4+ writable files or ~8,000+ staged lines), allow 480-600s for either developer_routine or developer_complex.
The ceiling is 900s. Repeat `teammate_wait` in 300s chunks while the run is pending.

- Private AGY revisions can continue across chats on the same `board` and canonical `source_root`.
  Only the Review card's latest completed run qualifies: it must have succeeded with the same teammate,
  model, effort and access. Use `fresh_session: true` on `teammate_request_changes` for a clean start.
  Restate scope: only this turn's staged files are available; earlier context may be remembered.
- For a warm handoff, pass `fork_from_run_id` to `teammate_assign` on a separate card. The successful private
  AGY source may be from another chat but must match the board, canonical `source_root` and model. No fallback.
  Reasoning effort may differ: debugger or architect at high can fork into developer_complex at medium.
  Never fork into tester or reviewer (including backups); their revisions also start fresh. Warm runs report `forked`.
- To inspect a supervised run from another chat, use `teammate_check(run_id, board=...)` with its board.
  Without `board`, checks stay in this chat. Ordinary runs are always chat-local.
- AGY and staged Codex writers: supply the absolute project Git root as `source_root`, exact relative `writable_paths`
  for edits or new files, and optional `read_paths` for existing reference files. Prefer 1-4 files in
  `writable_paths` per card (each staged file must be under 1 MiB) and split larger changes across cards rather
  than packing 6+ files into one turn. Omit `edit_plan`
  for coding; it is a test fixture. No directories, globs, shell or in-place edits. Review names
  `changes.diff` and `staged/`. Check the patch independently; it is not applied automatically.
  The staged Codex writer sends all named file contents to the pinned model, without tools.
  Supply the spec in the goal, acceptance check or read-only files, not in `context`. The
  entire UTF-8 request must fit in 128 KiB; narrow the paths rather than clipping files.
- AGY read-only roles: supply `source_root` and explicit `read_paths` to read only those staged
  copies. Without files, send a self-contained brief. No commands or test execution.
  Both private AGY modes allow `context` excerpts. Restate scope on every revision.
  Stage every helper, config or pattern file referenced in an AGY brief in `read_paths` or excerpt it in
  `context` because out-of-scope reads abort the turn immediately.
- Research: send a public `goal` and `public_brief` without project data, history, context or paths.
  With `web_research: true` in the roster, public role instructions are included. The researcher chooses
  its own queries and pages. Only native search is enabled (three starts; overrun stops the job
  after detection). The host allows three public HTTPS requests including redirects, then sends
  the pages back in the same session. Verify the returned citations independently. No MCP or
  automatic fallback. Other web_only roles still analyze supplied text without browsing.
- Tool-free Codex readers: send inline `context` (diff or excerpts), a project Git `source_root` with
  existing relative `read_paths`, or both. The reviewer requires at least one. Restate scope on revisions.
  Codex receives the full text of each named file, not filesystem access. The complete UTF-8 JSON request
  must fit in 128 KiB; narrow the scope rather than clipping. No tools, history or `writable_paths`.
  For **automatic** roles call directly. For a nonautomatic “context only” entry, use `preview` with
  `request_approval`, the desktop /teammate-approve command and the identical proposal with `preview_id`.
  Never substitute a route for a preview-only role.

1. `teammate_assign(teammate, goal, context?)` starts a run and returns a `run_id` at once. Add
   `wait_seconds` (up to 300) when you need this one result now.
2. Several runs, or other work meanwhile: `teammate_wait(run_ids=[...])` returns `done`, `pending` and
   `timed_out`. `teammate_check(run_id)` shows one run; long results page with `offset`.
3. `follow_up: true` gives a teammate a digest of its earlier runs in this conversation. `source_run_ids` (1-8
   finished runs from this conversation) hands it those runs' results.
4. When you report a result, keep the teammate's findings, citations and verdict word for word, and put your own
   commentary separately.
5. `teammate_message` steers a running teammate; `teammate_stop` cancels a run.

Supervised assignments share the profile's live-run cap (default 4) across conversations and routes.
One worker per board/card. On `too_many_live_runs`, check `holders` and wait rather than retrying.
Roster headroom is advisory; unknown is not spare capacity. Ordinary runs retain the conversation cap
(default 4, queued runs included).

## 3. A chain of Kanban cards

1. `teammate_chain(steps=[{title, teammate, body?}, ...])` creates 1-8 linked cards in the teammates lane.
   `start: true` also starts the first card.
2. Every lane card stays assigned to the lane. The `teammate` argument picks who works it; never assign a lane card
   to a teammate's name (that fails with `kanban_task_not_in_lane`).
3. Give each card to its teammate with `teammate_assign(kanban_task=..., teammate=...)`. The goal defaults to the
   card's title, and the results of the card's parents travel with it automatically.
4. When the teammate finishes, the card moves to **Review**. Review is not done: a dependent card stays not ready
   (`kanban_task_not_ready`) until you approve its parent.
5. Read the result before you approve it (`teammate_check`, or the card's summary), and approve only once the
   run's `kanban_outcome` is `review`: `null` means the handoff has not landed yet, so check again. Approve with
   `kanban_complete(task_id=..., summary=...)` when the user asked you to run the chain; otherwise report the
   result and let the user approve. Then give the next card to its teammate.
6. If it falls short, `teammate_request_changes(kanban_task=..., feedback=...)` reopens the card, records the
   feedback and starts the teammate again with its previous result. It never completes a card.
7. A failed or stopped run **blocks** its card with the reason, and the card stays blocked. Tell the user. To
   retry, fix the cause, unblock the card (`kanban_unblock`, or `hermes kanban unblock <card>`), then
   `teammate_assign(kanban_task=...)` again. `teammate_request_changes` only works on a card in Review. Never
   approve blocked work.

The plugin never marks a card done; only `kanban_complete` does. When the user asks for a whole chain, one turn
can run it: assign, wait with `teammate_wait`, verify, approve, assign the next card.

Optional `board` on these tools names another existing board; the run keeps that board through Review and rework.

## 4. Model, route and reasoning effort

A teammate's run reports what applied. Its `unsupported` field lists settings this Hermes build could not honour;
the run still goes ahead without them. Don't retry, and don't ask to edit the roster unless the user wants that.

- **Default:** a teammate uses the parent's provider and model, or Hermes' `delegation:` provider and model on
  builds that support them for plugin launches.
- **`model`:** must be served by the teammate's provider.
- **`route`** (a configured provider name): needs a Hermes build whose launch request takes a provider. A routed
  teammate skips the `delegation:` provider settings, including `delegation.request_overrides`, and should
  always set `model` too. Unrouted teammates keep the `delegation:` settings Hermes applies to subagents, including
  `delegation.request_overrides`.
- **Reasoning effort:** the global `delegation.reasoning_effort` applies to every teammate on any supported
  build. A per-teammate `reasoning_effort` needs a launch request that takes one; on Hermes 0.23.1 it is listed as
  `unsupported` and the global value applies. You don't need a roster override to get the global effort.

The README's Compatibility table lists which Hermes builds support each setting.

## 5. Waiting for results

`teammates_roster` shows `push_completion` under the host features. `on` means notices are configured, not that
delivery is confirmed: without Hermes' `allow_gateway_injection` consent, Hermes drops them while the roster still
says `on`. If you end your turn after assigning, give the user the run IDs. A one-line notice (teammate, run ID,
status) should start a new turn when a run finishes; read the result with `teammate_check`. If no notice arrives,
or the status is not `on`, use `teammate_wait` or `teammate_check`. Hermes can also wake the chat that created a card when the card
reaches Review; a wake for a card you already approved is only a late notice.

## Example

> Research what makes weekend pop-ups succeed, write a one-page plan from it, then review the plan.

1. `teammate_chain(steps=[{title: "Research pop-up success factors", teammate: "scout"},
   {title: "Write the one-page plan", teammate: "writer"},
   {title: "Review the plan against the brief", teammate: "reviewer"}], start: true)`
2. `teammate_wait(run_ids=[<started run>])`, read the result, then `kanban_complete` the research card.
3. `teammate_assign(kanban_task=<plan card>, teammate: "writer")`, then wait, verify and approve as before.
4. The same for the review card. Then report the reviewer's verdict word for word.
