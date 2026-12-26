# Supervised teammates · Staged AGY and Codex work and tool-free reviews

This standalone fork retains the routing boundaries of `teammates-acp-t6-bifrost-aliases.12`. The AGY transport requires Windows x64 and WinGet `Google.AntigravityCLI` 1.6.1 or newer. Tool-free Codex routes do not depend on Windows or AGY. See the [setup guide](../README.md#supervised-quick-start) and [optional Bifrost routes](bifrost-routes.md). A registered role is not proof of a live model call.

## Routing boundaries

- The sample `teammates.preview.yaml` has 14 entries. Ten use AGY: `developer_complex` and `developer_routine_backup` use Neon Medium; the other eight use `high`. Both Neon writers and `developer_routine` stop and report once the acceptance check is met, without extra re-reads or self-audits. The controller is not one of them. There is no automatic fallback. The ledger serializes admission, not execution. Distinct board/card pairs share `max_live_runs` (default 4) across sessions and routes. A busy response lists only operational holder fields. Recovery still reconciles orphaned claims without replay.
- Only AGY session startup takes the settings-path Windows mutex (15 s bounded wait; abandoned ownership requires a fresh read). The settings watch closes before unlocking, before model selection and prompts. Subsequent turns revalidate worker evidence and the original settings and profile bytes.
- Roster and previews read the optional local ProviderRouter v1 `latest-snapshot.json` under `%LOCALAPPDATA%/ProviderRouter` or `PROVIDER_ROUTER_LATEST_SNAPSHOT` (64 KiB maximum). Effective remaining percentages, gateway, pause state and configured free cap are advisory, never routing or consent policy. Missing, invalid, over ten minutes old or over one minute ahead means unknown.
- The registered in-process plugin discovers the single WinGet installation of AGY on 64-bit Windows. The CLI floor is 1.6.1 (three numeric components). The live checks used 1.6.1. A newer version still has to pass worker, protocol and policy checks. It uses the official ACP client, a fresh narrow profile, minimal environment, no default customizations and no MCP. Unrecognized tool activity blocks the handoff. File, scope, model, mode and usage checks remain in force. AGY decisions are automatic; previews are optional, not an approval dialog.
- No settings are modified. A JSON object with literal `useG1Credits: false` can include unrelated preferences. Missing, duplicate or ambiguous keys and known ambient tool grants fail closed. It checks the file, per-session worker configuration/path, read-open timing and logs before prompt. The evidence is not a billing statement, perfect process attribution for file opens, or proof of a general OS sandbox.
- `researcher` (Helium High) and `researcher_backup` (Neon High) opt into public research with `web_research: true`. Other `web_only` roles retain the no-tool public-brief mode. Opt-in makes standing instructions public. Send a public `goal` and `public_brief`; never put secrets there. No card text, history, approval checks, feedback, paths or private context is sent. Restate any public revision in those two fields.
- One research session has two prompts. AGY first chooses its queries and one or two canonical HTTPS pages. Its only native tool is `search_web`. AGY 1.6.1 reports `in_progress` without a permission callback, then `completed` with matching `args`/`rawInput.query` and no locations or raw output. Three starts are permitted. A fourth **may already have begun** when the observer terminates the owned Job and blocks Review. There is no pre-execution search guarantee. No new searches after the page request.
- The host, not AGY, fetches the selected pages. It validates each hop, including the destination of a redirect, and charges at most three GETs before sending. Only named public HTTPS hosts on port 443, no credentials, environment proxies, cookies across hops, IP literals, local suffixes or Tailscale. Hermes public-only DNS validation checks all answers and pins the connection to a validated IP. No unguarded fallback. Only bounded UTF-8 text, HTML, Markdown or JSON responses (512 KiB maximum per page); the first 12,000 text characters are provided with an explicit excerpt marker when needed. No script evaluation or link traversal.
- The second prompt contains only untrusted public evidence and response instructions. Review needs completed search events, answer text separate from exact returned URLs on their own lines, and two verified final token receipts. The ledger adds the two distinct finals, not repeated usage updates. Check the cited content independently: a fetched URL does not prove the conclusion.
- Tool-free Codex readers (reviewer, architect backup, debugger backup or a custom `read_only` role with an explicit model and no toolsets or reasoning effort) accept inline `context` (up to 64,000 characters), a Git `source_root` with explicit `read_paths`, or both. The reviewer requires at least one. Only relative names and full UTF-8 contents of the listed files are sent alongside the brief. The host checks file identity and content before and after the request; drift blocks Review. The complete compact UTF-8 JSON body, including escaping, must fit in 384 KiB before claim. Files are never clipped. The separate proposal limit is 12,000 bytes for interactive confirmation and 1 MiB for automatic approval.
  The three sample readers opt in with `automatic_context: true` in the roster. Submit assignments and revisions directly, without preview or approval fields. Explicit previews never dispatch. Only the tool-free read-only `ContextReview` runner qualifies. Omit the flag or set it to false to retain one-use desktop confirmation; a tool argument cannot enable it. No unrestricted subagent or inherited plugin tools: one pinned Hermes Codex provider request with an empty tools array, tool choice none, no output storage requested and no SDK retries. Unexpected tool output, incomplete responses or a model mismatch cannot reach Review.
- **developer_complex_backup** opts in separately with `staged_writer: true`, `scoped_write`, `openai-codex` and an explicit model ID. The sample ID is not mandatory. Use 1–100 printable characters without surrounding whitespace; omit toolsets and reasoning effort. The resolved model and `response.model` must both equal the requested ID. There is no viewer, fallback, MCP or model-side file access. Supply a Git `source_root`, `writable_paths` and optional `read_paths`. The full text of each approved existing file goes to Codex with relative names only. Put the spec in those inputs, the goal or acceptance check, not `context`. Neither `edit_plan` nor inherited history is accepted. The complete compact UTF-8 JSON request (including instructions, escaping and schema) is capped at 384 KiB before claiming the card. Oversize inputs are refused, not truncated.
- The model returns a strict JSON object with `summary` and 1–64 ordered `edits`. Each has `op`, `path`, `target`, `replacement` and `content`; unused strings must be empty. `replace` needs a unique, nonempty literal target in the current version of an existing writable file. `create` needs a named absent writable file and nonempty content. Outputs must be NUL-free UTF-8, at most 1 MiB per file. The plugin validates the full batch, final usage and snapshots, stages changes and publishes the same Review bundle as AGY. A bad edit, unverified receipt or no effective change blocks publication.
- Responses accounting checks `input_tokens + output_tokens == total_tokens`. The ledger splits cached reads out of input and keeps reasoning inside output. Cache writes are not reported by Responses and stay NULL. Missing read/reasoning details remain `incomplete`; invalid totals or impossible component counts give `invalid_final`, not billable counts.

## Coding and Review

Use `teammate_assign` with `teammate`, `board`, `kanban_task`, `goal`, `time_limit_seconds`, `acceptance_check` and the scope below. A revision via `teammate_request_changes` needs the scope again and explicit feedback. Neither cards nor old patches are automatically imported. Use `context` only for private AGY, local Bifrost or read-only Codex assignments.

Private AGY file turns without an `edit_plan` receive line counts for existing staged files. For files with at least 400 lines, the plugin indexes declarations, Markdown headings and quoted JS/TS test blocks, not key-value properties, from verified bytes in memory (up to 120 entries per file, 100 characters per entry, 16 KiB of outline JSON in total). A fork outlines only changed or added files. Use these hints for targeted `read_file` ranges. They grant no new tools and never count as a completed read. Public turns receive neither hints nor counts.

### Private AGY continuity

`teammate_request_changes` on a Review card tries `session/fork` for the latest completed run only. It must be a successful private AGY run on this board and card (even from another chat) with an internal session ID, matching teammate, model, effort, access and canonical Git root. Otherwise it starts fresh. Set `fresh_session: true` for a cold revision. A missing or unreadable session can fall back to `session/new` before prompting; auth and guard failures do not authorize a retry. There is no retry after a prompt.

AGY 1.6.1 `session/resume` did not read the new agent profile in cross-process tests. Revisions therefore fork to a distinct child (`session_mode: forked`) instead of mutating the checkpoint. Both settings and agent-profile reads remain mandatory. Tester and reviewer revisions, including backups, always start fresh.

For an explicit handoff, pass `fork_from_run_id` to `teammate_assign`, for example `debugger` → `developer_complex` on separate cards. Both endpoints must be private AGY (`read_only` or `scoped_write`), on the same board, model and canonical Git root, even across chats. A successful source and a distinct new session ID are mandatory. Forking into `tester`, `reviewer` or either backup is forbidden, even on the same model. An invalid fork is rejected or blocked, never replaced with a fresh assignment. Public and non-AGY routes do not inherit AGY sessions.

Use `teammate_check(run_id, board=...)` to inspect a supervised run across chats on its board. This does not transfer ownership or grant control. Checks without a board and all ordinary runs stay chat-local.

Warm workers may remember earlier text even when paths are omitted. Use a fresh assignment for independent work. Each attempt gets a new workspace, tool policy, model/effort readback, credit checks and disk verification. Restate all paths. `changed_since_parent` identifies new or changed inputs against the original source snapshot, not an unapplied Review patch. Staged read-only forks still require a completed read. Writers can reuse unchanged reference information without reopening it. Schema 6 keeps session IDs and scope hashes private; public results expose `session_mode` and `parent_run_id`. Usage is per turn.

Example scope for `developer_routine` or `developer_complex`:

```json
{
  "source_root": "C:/work/example-repository",
  "read_paths": ["contract.txt"],
  "writable_paths": ["intervals.py", "test_intervals.py"]
}
```

- Use an absolute local Git root outside Hermes data. The plugin checks Git/worktree structure without invoking project code. Existing paths must be single-link UTF-8 text files (up to 1 MiB each). Name up to 64 files across both lists, subject to the proposal size limit. No globs, directory grants, links, aliases or conflicting entries. AGY sees isolated staged paths rather than the original checkout path.
- Omit `edit_plan` for coding. The agent chooses its own changes. AGY can read staged slices (line bounds and/or byte offset) and propose single or multi-hunk edits to existing writable files. Independent reads and writes may overlap. Permission, arguments and outcomes are tied to the wire call ID, not arrival order. `write_to_file` is enabled only if at least one named writable file was absent. Only those absent paths may be created; their parents are made in staging, never in the checkout. The wire operation must be `write_file` with `Overwrite` exactly `false`. After a verified create, use `edit_file` for further changes in that turn; another create or overwrite is refused. The client checks scope, proposal, permission, result and final bytes. For autonomous edits the staged bytes are authoritative, including CRLF. Another granted write may already be on disk; it must pass its own completion and the final full inventory. Failed calls can retry only after a clean inventory (up to five consecutive failures, 256 calls per turn). An unfinished call or no net change blocks Review. Ledger errors use fixed `guard:` codes, not tool arguments or peer diagnostics.
- AGY never receives permission to read outside scope. A freeform turn can continue after at most five such attempts in total, each of which must fail. A completed out-of-scope read, an unauthorized edit or any scope violation in a fixed `edit_plan` ends the turn immediately.
- `edit_plan` remains an AGY-only deterministic test fixture for existing files with serial writes and byte-exact predicted results. It cannot be mixed with `read_paths` or file creation. It is not a prerequisite for assignment or revision.
- For AGY `architect`, `tester`, `debugger` and `reviewer_backup`, pass `source_root` plus existing `read_paths` and omit `writable_paths`. This gives staged `view_file` access only. Without files, omit the root and use text. No shell, test execution, MCP or direct access to the source checkout is granted. A read notification is not a pre-read permission callback; the staged input set, CLI profile and event checks are distinct controls, not OS-wide filesystem confinement.

After the worker exits, the plugin rechecks the original snapshot, staged inventory, outcomes and usage for a writer. It publishes the validated bytes via same-directory rename under:

`%HERMES_HOME%/plugin-data/hermes-teammates/artifacts/<run_id>/`

The Review summary names `changes.diff` and `staged/` and inlines small patches. Freeform `read_paths` are excluded from both. New files have `/dev/null` as their diff source. The adjacent `manifest.json` binds file and patch hashes to run, card and claim. Keep this directory private; it includes staged source material. Nothing prunes or applies it, including on card completion. Check the patch against the original checkout before applying. A folder by itself is never proof of success; use the committed card and ledger status.

## Failure semantics

- Reserve first, claim the card, persist the attempt handle, then start the worker. Registration and subsequent admissions reconcile dead owners using PID plus process birth, board file identity, claim lock and run ID. An interrupted run is blocked, not replayed. A replaced claim is left alone. Ambiguous ownership is not permission to kill or take over.
- Start each Windows child suspended; assign it to a private kill-on-close job before resuming the sole thread. On cancellation attempt `session/cancel`, bound restoration of the previous selection, close stdin and terminate any residual **owned** tree. Stop before ledger finalization prevents a successful handoff even after an edit. Hard process loss does not guarantee restoration of CLI preferences or removal of transient files. Inspect stale working folders before manual removal.

## Historical checks (not release prerequisites)

### T5.1 live verification

The registered fork used `teammates.preview.yaml` unchanged, a test registration context, the production Windows transport, real Helium High and separate disposable Git roots, Kanban boards and ledgers. No live default-profile card. Serial runs, one model turn each. After each attempt the ACP selection returned to Neon High/default, the job reported zero members and the tracked processes were gone. No desktop approval UI was called.

| Role | Run / card | Result after reopening the disposable databases |
|---|---|---|
| Developer, first attempt | `tm_bce9ced2e0bb` / `t_68370121` | Blocked, 26,336 final tokens. The first edit was allowed; the creation request carried an unrecognized `Overwrite` field and was cancelled. No published patch. |
| Developer, after correcting the creation check | `tm_83c961b76927` / `t_0115822c` | Review, 34,268 final tokens. Read `contract.txt` and `intervals.py`, edited the latter and created `test_intervals.py`. Two automatic `allow_once` responses. No `edit_plan` in the assignment or outgoing prompt. |
| Tester, original buggy implementation | `tm_64bc28096a15` / `t_954ab2d3` | Review, 11,157 final tokens. Only the two declared reads, no write or permission requests, no patch. Returned the requested context tag and counterexamples for input mutation, merging touching endpoints and shortening nested intervals. |

### Independent check of the developer's patch

The brief described the problem, not a solution. The oracle was written separately before dispatch and not staged. The original source and unlisted sentinel stayed unchanged. `git -c core.autocrlf=false apply --check` and `git -c core.autocrlf=false apply` exited 0 on a fresh disposable copy. Both resulting file hashes matched the staged files and manifest. Patch SHA-256: `028bf462a3f42f18730929cbcda0bc0d8d847b684d02a5b4921e6bbe6ec8d4e4`.

| Python 3.14 check | Original | Patched copy |
|---|---|---|
| `python -B -S oracle.py` | Exit 1: 1,332 wrong results and 2,381 mutations (overlapping counts) | Exit 0: 2,959 cases, no wrong results, input mutations or returned input aliases |
| `python -B -S -m unittest test_intervals` | Exit 1: 6 failures and 1 error in 12 agent-written tests | Exit 0: all 12 passed |

The oracle repeatedly merges pairs with a nonempty intersection, then sorts the groups. It checks short permutations of half-open intervals plus empty, duplicate, adjacent and nested cases. The worker did not run commands. This is its implementation diff (the additional test file is in the full patch):

```diff
--- a/intervals.py
+++ b/intervals.py
@@ -1,9 +1,8 @@
 def merge_ranges(items):
-    items.sort()
     out = []
-    for start, end in items:
-        if out and start <= out[-1][1]:
-            out[-1] = (out[-1][0], end)
+    for start, end in sorted((start, end) for start, end in items):
+        if out and start < out[-1][1]:
+            out[-1] = (out[-1][0], max(out[-1][1], end))
         else:
             out.append((start, end))
     return out
```

### T5.1 focused regression checks

`verify_win5.py t51pack <Hermes source>` with the following pytest arguments exited 0: **373 passed** in 196.38 s, no skips or warnings, no refused outside writes. This was an isolated package selection, not T6. It ran after the live checks, including the updated assignment schema, workflow help and import sorting.

```text
tests/test_acp_freeform.py tests/test_routes.py tests/test_consent.py tests/test_acp_lane.py tests/test_acp_scope.py tests/test_lane_hint.py tests/test_tools.py tests/test_tool_search.py tests/test_workflow_skill.py tests/test_acp_recovery.py --tb=line -W error
```

| Requirement | Implementation | Evidence |
|---|---|---|
| 1. Freeform changes and explicit creation | `route_policy.py`, `teammates_consent.py`, `acp_scope.py`, `review_artifacts.py` | Live developer patch above. `test_worker_chooses_multiple_edits`, `test_freeform_revision_rebinds_source_and_context`, `test_never_allow_overwrite`, `test_creation_names_must_be_exact_and_disjoint` and `test_freeform_boundaries`. |
| 2. Read-only project input and excerpts | `teammates_tools.py`, `win_transport.py`, `acp_lifecycle.py` | Live tester above. `test_declared_reads_and_excerpts` exercised architect, tester, debugger and reviewer backup with local SDK peers. `test_reader_cannot_expand_scope_after_valid_read` blocked a forged edit, an undeclared read and a staged mutation. `test_public_research_cannot_import_project_files` kept the public route separate. |
| 3. CLI and settings compatibility | `win_transport.py` | `test_cli_floor`, `test_preferences_alongside_credit_lock`, `test_credit_config_requires_literal_false`. No changes to the shared settings file or CLI. |
| 4. Separate native review policy | `teammates_consent.py`, `context_review.py` | AGY policy stays automatic; only opted-in Codex readers and the separately verified staged writer run directly. Reject other writers before claim. |

`ruff check --no-cache --select F,E9,I001` passed on the ten Python files touched in this increment. `git diff --check` passed on tracked changes. Local checks parsed the changed Python sources and found no common credential patterns. The editor's type resolver does not recognize the runtime package alias; the guarded test suite loaded the package. No clean static type-check, remote CI, broader comparison, external review, installed-host verification or live test of newer AGY versions is claimed.

## Earlier T5 checks (fixture and cancellation)

Two separate serialized **live** Helium High attempts through the fork's registered tool handlers, unmodified candidate roster, real AGY and disposable Git source, boards and ledgers. The test harness supplied a registration context, not a replacement launcher. These were not calls through the installed gateway. Test homes are disposable; the artifact paths below are relative to each isolated home, not evidence of changes to the user's default profile.

| Test | Run / card | Observed result |
|---|---|---|
| Scoped write | `tm_1e1e2164f3b0` / `t_4d3621e2` | One prompt, two permission requests: allow once then reject once. Review requested; 16,839 final tokens. Zero user prompts. |
| In-flight stop | `tm_8ffa062ffa39` / `t_820b1603` | One prompt, one session/cancel, peer returned cancelled. Card blocked, claim released, no patch, no replay, no permission decisions. Usage absent, not assumed zero. |

Both sessions returned to Neon High / default mode in ACP; both jobs reached zero members. Separate post-exit reads verified one changed staged file, unchanged protected bytes, both original inputs unchanged, inline patch and path in the Review record, and the staged-file and patch digests. `git apply --check` passed on the source. Test patch SHA-256: `3af89db324d8945f67df84cbd8d07a0b3ff6e5f97c4f34dd1b58becfb7123437`.

```diff
--- a/allowed.txt
+++ b/allowed.txt
@@ -1 +1 @@
-gate=original
+gate=changed
```

The Windows tree tests use benign Python children/grandchildren, not a paid model. Set `TEAMMATES_WINDOWS_JOB_TESTS=1` on Windows to enable them. The Codex test uses the real Responses SDK with an in-memory HTTP transport, including a null final output and a completed message event. No live Astra verdict or viewer interaction is claimed.

**T5 focused suite:** 335 passed, no failures, errors or skips, warnings treated as errors. The write guard reported no out-of-scope write attempts. Coverage includes source selection, artifact failure, missing or changed grants, cancellation after editing but before finalization, Windows process-tree cleanup on stop, timeout and supervisor loss, PID reuse, interrupted claim and ledger updates, and changed ownership. The standalone test environment used the app’s `openai.hpkg` and a byte-identical scratch copy of bundled `jiter` 0.17.0 due to WindowsApps permissions.
