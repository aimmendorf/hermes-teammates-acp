# Supervised Teammate Modes, Revisions, Warm Handoffs & Limits

For an automatic AGY or native role, send the full scoped assignment or revision directly. Include the
board, card, teammate, goal, time limit, acceptance check and role-specific scope. Revisions also need
feedback. Do not ask the user to approve the run. The client handles permission callbacks according
to the scope. `preview: true` is a dry run, not a required step.

For the supervised roster the card is a claim and handoff target, **not** an automatic prompt.
Supply `board`, `kanban_task`, `teammate`, `goal`, `time_limit_seconds` and `acceptance_check`.
Use separate cards for authorized parallel assignments. Never silently retry, change providers or promote edits.
Set `time_limit_seconds` to 180-300s for read-only work or small routine edits (1–3 files). For large edits
(4+ writable files or ~8,000+ staged lines), allow 480-600s for either developer_routine or developer_complex.
The ceiling is 900s. Repeat `teammate_wait` in 300s chunks while the run is pending.

## Revisions & Warm Handoffs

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

## Role-Specific Scope & Payloads

- **AGY and staged native writers:** supply the absolute project Git root as `source_root`, exact relative `writable_paths`
  for edits or new files, and optional `read_paths` for existing reference files. Prefer 1-4 files in
  `writable_paths` per card (each staged file must be under 1 MiB) and split larger changes across cards rather
  than packing 6+ files into one turn. Omit `edit_plan`
  for coding; it is a test fixture. No directories, globs, shell or in-place edits. Review names
  `changes.diff` and `staged/`. Check the patch independently; it is not applied automatically.
  The single-shot `staged_writer` sends all named file contents to the pinned model, without tools.
  Supply the spec in the goal, acceptance check or read-only files, not in `context`. The
  entire UTF-8 request must fit in 384 KiB (bifrost-local writers: 128 KiB); narrow the paths rather than
  clipping files.
- **Native routes:** `openai-codex`, `google-ai-ultra` and `anthropic` support `automatic_context` for
  `read_only` or `staged_writer` for `scoped_write`. Pin a model; omit toolsets and reasoning effort.
  Anthropic is opportunistic: both recommendations and dispatch require a fresh live quota snapshot
  without errors, exhaustion or active cooldown. Choose another route if unavailable.
- **Codex `staged_tool_writer`:** opt into this mode alone for `openai-codex` with `scoped_write`,
  a pinned model, no toolsets or reasoning effort. Up to 64 files (1 MiB each) are staged, not sent
  in one prompt. Use `file_manifest` and `search_file` to locate targets before `view_file`.
  Use `edit_file` for exact replacements and `write_file` only for declared new files. No shell or network.
  The sixth denied read or any unauthorized write aborts the run. Limits: 24 model turns, 64 tool calls
  and the assignment deadline. Review the bundle before applying.
- **AGY read-only roles:** supply `source_root` and explicit `read_paths` to read only those staged
  copies. Without files, send a self-contained brief. No commands or test execution.
  Both private AGY modes allow `context` excerpts (up to 64,000 characters). Restate scope on every revision.
  Stage every helper, config or pattern file referenced in an AGY brief in `read_paths` or excerpt it in
  `context`. Out-of-scope reads are refused: a freeform turn tolerates at most 5 out-of-scope read attempts,
  each of which must fail; a completed out-of-scope read, an out-of-scope edit or any miss in a fixed
  `edit_plan` fails the turn immediately.
- **Research:** send a public `goal` and `public_brief` without project data, history, context or paths.
  With `web_research: true` in the roster, public role instructions are included. The researcher chooses
  its own queries and pages. Only native search is enabled (three starts; overrun stops the job
  after detection). The host allows three public HTTPS requests including redirects, then sends
  the pages back in the same session. Verify the returned citations independently. No MCP or
  automatic fallback. Other web_only roles still analyze supplied text without browsing.
- **Tool-free native readers:** send inline `context` (diff or excerpts), a project Git `source_root` with
  existing relative `read_paths`, or both. The reviewer requires at least one. Restate scope on revisions.
  The model receives the full text of each named file, not filesystem access. The complete UTF-8 JSON request
  must fit in 384 KiB (bifrost-local: 128 KiB); narrow the scope rather than clipping. Inline `context` is
  limited to 64,000 characters. No tools, history or `writable_paths`.
  For **automatic** roles call directly; they skip the approval dialog and its 12,000-byte proposal cap.
  For a nonautomatic “context only” entry, use `preview` with `request_approval`, the desktop
  /teammate-approve command and the identical proposal with `preview_id`. That proposal must fit the
  12,000-byte dialog without clipping.
  Never substitute a route for a preview-only role.
