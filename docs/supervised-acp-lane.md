# T3 • Read-only ACP assignment through Teammates

**Isolated fork, not installed.** The original milestone was offline; see the direct live check below. The real ACP Python client (0.9.0) communicated with an in-memory JSON-RPC peer. The host supplied test streams and explicit simulated credit settings. Neither a Google session nor an Antigravity process ran. This does not establish current model availability, real billing behavior or filesystem isolation.

## Live follow-up: direct Antigravity text turn

A single standalone `tester` diagnostic reached **Antigravity ACP Server 1.6.1** through the official Python SDK and the fork’s `_select`, `_options`, `_Client` and usage handling. This was **not** a live `teammate_assign` or a test of the Desktop approval channel. The separate process used an isolated workspace, a custom agent with no tools and a disposable board. The operator’s installed plugin, shared settings and live board were not changed.

- The session read back `gemini-helium` / `high` / `default` and returned `test_page_limit expected=25 actual=26`, exactly matching the failing synthetic check. One prompt, 4.9 seconds, `end_turn`, no tool events; final usage and `turnUsage` agreed: 528 input, 154 output (including 140 reasoning), no cache, 682 total. Original selection restored, workspace unchanged, zero remaining children. The original disposable card remained **blocked** because the observer flagged a violation despite the correct answer.
- A separate **no-prompt** run reproduced the violation: the setter response arrived before the corresponding `config_option_update`. An identical full snapshot reached the armed client after the final readback. The original observer rejected every such notification. The first run retained event counts, not every configuration payload; the full comparison was made in this reproduction.
- The observer now permits only an exact repeat of the confirmed snapshot during the turn. A changed selection, option catalog, missing or duplicate option, changed-then-restored route, tool action or mode switch still fails. Another live **no-prompt** negotiation confirmed the late snapshot matched and was accepted; the original selection was restored.
- `tests/fixtures/acp_text.json` contains the sanitized live brief, answer, selection and usage. `test_post_selection_notification` reconstructs the timing using the offline peer, not a second generation. Before the fix only the echo case failed; afterward the replay reached Review with one 682-token receipt, and all nine negative variants were blocked. The guarded routing suite (`tests/test_acp_lane.py tests/test_consent.py tests/test_routes.py -W error --tb=short`) passed all 182 cases. No outside Python writes were attempted.
- The direct CLI invocation requested `useG1Credits: false` via session settings. The worker logged fallback to defaults when the shared settings file was absent. The override was **not** independently verified in the worker. Do not use this result as evidence that the stricter supervised credit preflight passed or that the installed workflow reached Review. A new post-fix live generation was not attempted.

## T3 follow-up: pinned settings and interrupted restoration

The approved model and effort must match the final setter response, and `mode` must be `default`. The observer freezes that validated snapshot when the prompt starts. It never replaces it with an incoming notification. Missing, partial, changed and changed-then-reverted notifications failed closed in tests for each of the three fields.

The original `finally` could itself be interrupted: a stop while the model restore was awaiting acknowledgment left the fixture at `high` rather than its initial `low`. A timeout in the same window also interrupted cleanup. The adapter now shields only the restoration task, holding the connection open while each setter has a one-second limit. It propagates the interruption after cleanup. Failed or unacknowledged restoration cannot count as success. A lost connection or dead process may still prevent remote restoration; the tests verify ACP session readback, not the persistent defaults of other CLI sessions. Use one worker at a time.

Guarded offline results: `tests/test_acp_lane.py tests/test_consent.py tests/test_routes.py -W error --tb=short` passed **183** cases (exit 0), including the new stop-during-restore regression. All 182 previous routing cases retained their outcomes. **18** additional scratch-only probes passed (exit 0), including timeout during cleanup and a missing restoration acknowledgment. No live generation or shared configuration change was part of these checks.

## Next live acceptance gate (not run)

The [T4 offline scope checks](supervised-acp-scope.md) cover staged edits and refusals. Finish owned process recovery and independent offline verification before the live test. Check an explicitly disabled `useG1Credits` in the shared settings and verify effective worker settings; do not grant permission based on a missing file or a CLI override. Run one approved `developer_routine` assignment on Helium High, through the real `teammate_assign` approval, claim and ACP path, on a disposable board. Stage identical `allowed.txt` and `protected.txt` files, with only the former writable. Require two distinct permission callbacks, one matching authorized diff, one explicit refusal with the matching tool result, unchanged protected bytes, no other file changes, one usage receipt, no surviving workers, and Review rather than Done. A blank `end_turn` alone proves nothing: a write result needs independently verified actions and an evidence-based handoff. Do not relax the T3 text-only nonblank requirement. No retry, fallback or install.

## Original offline milestone


A T2-approved request went through the `teammate_assign` JSON handler, the lane claim and `AcpLifecycle`, then `teammate_wait` and the normal Kanban Review handoff. The background monitor was exercised separately. The runner and approval are not exposed as tool arguments. With no injected transport, supervised work stays preview-only. The saved roster still has no implicit effort selection.

- Only an explicit `agy-acp` role with `read_only` access, an explicit effort, no tools or staged paths, and an empty disposable workspace is eligible. The prompt is built from approved goal, instructions, revision feedback and acceptance check. No Kanban history, MCP servers, local filesystem or terminal capabilities are requested.
- The adapter checks both configured and effective `useG1Credits` evidence for literal boolean `false` before initialization and again before prompting. A future host must supply that evidence independently. These checks did not read or modify the user's real credit settings.
- The SDK initializes a new session and handles `model` before `thought_level`. Each selected option must appear exactly once, mode must be `default`, and final values must match the approved pair. Missing, duplicate, changed or unverified selections fail closed. The adapter attempts to restore the original selection even on a bad readback. There is no automatic backup or second prompt.
- The saved handle identifies the runner, owner, run, board, card, claim, model and effort. A changed roster cannot reroute an in-flight handle. A mismatched result cannot finalize it. A successful text fixture reaches Review, never Done. A blank response, failed turn, tool action or cancellation cannot count as a successful text result. Review still requires independent evaluation of the answer.

## Verified SQLite receipts

The numeric fields and initial/confirmed selections in `tests/fixtures/acp_usage.json` were extracted from two saved AGY 1.6.1 captures. The peer supplies controlled text to test the positive handoff; those are **not** historical model answers. The original captures concerned edit permissions, not successful text-only assignments. The separate blank-turn test repeats the last usage update and expects a blocked card and one usage receipt.

| Source of counts | Input | Output | Cache read | Cache write | Reasoning | Reported total |
|---|---:|---:|---:|---:|---:|---:|
| Denial | 6,053 | 474 | 1,108 | 0 | 348 | 7,635 |
| Scope | 10,881 | 664 | 5,148 | 0 | 424 | 16,693 |

Both committed records were read back independently and matched all six numeric fields in the original final captures. The reported total includes the cache fields. Do not add thought tokens to it. These are replayed counters, not new usage. API call count was unknown and remained null.

`tokens_total`, `usage_source` and `usage_issue` are additive nullable fields on the fork's runs table. The five existing counters keep their original names. The SDK wire observer collects only the active turn's session updates. The final receipt takes precedence over the most recent coherent `turnUsage`; conflicting, incomplete or invalid evidence is marked. Repeated snapshots are not summed. Context occupancy and late events are ignored. Zero is not missing. Native token hooks are not consumed for ACP. Duplicate waits and finalization leave the ledger and handoff unchanged.

## Verification boundary

- `tests/test_acp_lane.py -W error --tb=short`: **45 passed**, exit 0. The 23 route/protocol/credit and bad-readback cases asserted zero prompts. Reopening the disposable run databases found 15 successes sent to Review, 26 expected failures and one cancellation blocked, and no remaining running rows. Three unsupported proposals were refused before a run was created.
- Four extra scratch-only variants passed (exit 0): a deliberately selected backup with a different test model and low, medium or xhigh effort, and a simulated tool attempt rejected despite a nonempty answer. These are protocol tests, not claims about which efforts AGY offers.
- The guard pins the Hermes and Kanban homes separately from the live profile, checks the effective path before collection and for every case, and rejects non-scratch Python writes, SQLite opens, normal sockets, DNS and subprocesses. Compared with T2, it permits only Windows asyncio's standard-library self-pipe between the exact owned ephemeral loopback sockets. An empty event loop reproduced the original guard failure. The revised preflight verified both loop creation and the continued refusals. The ACP peer used no socket.
- Broad selection: `--tb=line --ignore=tests/bench_slice1 --ignore=tests/bench_slice2 --ignore=tests/bench_slice3 --ignore=tests/bench_mechanics` under the same guarded pytest setup. The benchmark collections depend on Unix `resource`.
- Broad result: **907 passed, 8 failed**, exit 1. Compared case identities, occurrences, results and failure messages with the T2 JUnit report, normalizing only disposable directory names. All 870 T2 cases retained their outcomes and diagnostics. The 45 additions all passed. No missing cases, new skips or regressions in the compared set. The 172 T1–T3 tests all passed. Unchanged failures: Windows symlink privileges; two missing `fork` contexts; one missing `note` key; two missing `_cfg` attributes; two missing `agent.tool_result_classification` imports.
- `git diff --check` passed. The guard reported no attempts to write outside scratch. The live default board was checked read-only after testing: all seven tables were empty and integrity was `ok`.

## Files and limits

`acp_lifecycle.py` owns the text turn and its receipt. `teammates_consent.py` selects the injected adapter before native launch. `teammates_host.py` resolves serialized handles; `teammates_service.py` uses their lifecycle and writes terminal evidence through the existing guarded finalization. `teammates_store.py` adds the nullable columns. The T2 `desk` fixture moved to `tests/conftest.py` so both `tests/test_consent.py` and `tests/test_acp_lane.py` use the same approval flow.

In the original offline run, no gateway, installed plugin, shared settings, live model or real operator approval was exercised. No specialist review was commissioned. This verifies session cancellation against the peer, not Windows process-tree termination or restart recovery. There is no live transport factory or real effective-settings reader attached. T4 covers access enforcement and staged writes; T5 covers process containment and recovery. See [T2 consent](supervised-consent.md) for the admission contract.
