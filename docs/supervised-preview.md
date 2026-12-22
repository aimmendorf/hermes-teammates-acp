# Supervised Teammates • T1 offline preview

**Status:** local fork of `100yenadmin/hermes-teammates` at `28a7eb0d47afc09e75d535878e617775684f25da`, branch `t1-supervised-preview`. Not installed. No runner, approval grant, provider registration, automatic fallback, live web search or rollout. The controller stays in the current conversation; the seven specialists and their explicit backup variants live in `teammates.preview.yaml`. No effort level was selected on the operator’s behalf.

## How to exercise it

Use the fork’s tests in a disposable environment with Hermes 1.0.7 importable, pytest and pytest-timeout. Do not point a live gateway at this checkout. Set `HERMES_HOME` and **independently** set `HERMES_KANBAN_HOME` to fresh disposable directories; clear DB/board pins. Verify `hermes_cli.kanban_db.kanban_db_path()` is within the disposable root before invoking pytest. The autouse fixture also pins a separate Kanban home for each case. The receipt below is for the isolated tests, not a live agent session.

```text
python -m pytest -q -p no:cacheprovider tests/test_routes.py
python -m pytest -q -p no:cacheprovider tests/test_routes.py::test_sample_routes_use_real_loader_and_public_handler
```

The second command checks the YAML through the real roster loader and the tool handler with the test lifecycle. It verifies the entire explicit routing table. Example inputs to **this fork's** `teammate_assign` handler, not the installed version:

```json
{"preview":true,"teammate":"reviewer","goal":"Inspect the proposed diff for regressions."}
```

```json
{"preview":true,"teammate":"developer_routine","goal":"Check the proposed scope.","writable_paths":["allowed.txt"]}
```

For a writer, the **operator** sets `preview_root` in the isolated plugin settings, not in the request or roster file. The file must already exist beneath that absolute local directory. The tool inspects file metadata, not contents. A preview returns the requested role, explicit variant, route, model, requested effort or null, access, scope, host incompatibilities, and why execution is blocked. It grants no tools, reads no board history, makes no claim, and creates no ledger run. A board/card pair is an unverified reference, not evidence a card exists. Quota is unknown; the offline check does not contact providers.

## Fail-closed rules

- `access` on any entry, `route: agy-acp`, or a nonempty `preview_root` triggers supervised validation for the whole roster. A legacy roster without any of these markers keeps upstream behavior. **Never send these inputs to an older installed plugin**: it may ignore a new parameter and run an assignment.
- Each supervised role requires `route`, `model` and `access`. The two supported routing labels here are `openai-codex` and `agy-acp`. Model names are data, not a compiled-in mapping; live availability and exact effort negotiation remain unverified. The `_backup` suffix requires a primary with identical access. Select backups explicitly. An unspecified or unsupported native effort is not treated as applied.
- Omit `toolsets`. No tools are enabled by preview. Supply a self-contained goal; no history, source runs, raw parent context or caller-supplied route overrides. `read_only` and `web_only` cannot request writes. `scoped_write` requires a nonempty array of literal files; reject absolute paths, traversal, alternate data streams, Windows devices, case duplicates, links, reparse points, directories and missing files. These are preview checks, not an OS sandbox or a guarantee against a later file swap.
- Calling an execution path on a supervised role is refused. Revisions cannot reopen a card, and no chain containing a supervised role may start. The revision scope field is reserved and rejected until a supervised revision flow exists.

## Findings to carry into later work — not implemented

1. **T2:** `PluginContext.ask_choice` is available to a synchronous slash command (`hermes_cli/plugins_context.py:512`, `hermes_cli/plugin_choices.py:81`). The Desktop gateway binds a viewer picker (`gateway/session_commands.py:559`, `gateway/plugin_command_choice.py:66`). An in-process offline viewer fixture exercised an explicit choice, denial, cancellation, invalid response and absent viewer; the request resolver refused a mismatched session predicate and replay. This is not a live Desktop identity test. A slash string is not authorization. Require an eligible attached viewer, session and immutable preview binding, expiry, a fresh affirmative choice and atomic consumption before any claim or reopen. No generic allowlist or fallback to model-supplied consent.
2. **T4:** Keep Astra as the requested native reviewer. Prefer supplied diff context with no project tools. `agent/subagent_lifecycle.py:232,302` rejects per-tool blocks and treats an empty allowed list as inheritance. `agent/subagents/toolsets.py:105–117` can append MCP tools even to a narrow request. In the host fixture a `todo` request also yielded the parent MCP fixture by default. Do not enable review until effective tool isolation is independently proven; do not switch models automatically.
3. **T3/T5:** Installed `agy 1.6.1` CLI help confirms `--include-default-customizations` defaults to true. Require `--include-default-customizations=false`. A disposable Windows test used `CreateProcess(CREATE_SUSPENDED)`, assigned the process to a kill-on-close Job Object, verified membership and resumed the retained primary thread. Closing the job stopped the child and grandchild. These were Python sleepers, not AGY. ACP cancellation, stdio and restart recovery still need separate tests.

## Verification receipt

- `tests/test_routes.py`: **61 passed**, exit 0. The separate in-process plugin registration check used a temporary settings context, the real roster loader and the real tool handler. All 14 explicit previews returned the expected identity; 14 non-preview attempts were refused. No DB appeared in that scratch home. Both staged files were unchanged. A separate real Windows directory junction to a sibling folder was rejected as `invalid_scope`.
- Non-benchmark comparison: pytest with `-q -p no:cacheprovider -p pytest_timeout --tb=line --ignore=tests/bench_slice1 --ignore=tests/bench_slice2 --ignore=tests/bench_slice3 --ignore=tests/bench_mechanics`. Both runs used a temporary Python audit guard rejecting external writes, network and subprocess starts, a separate home and a per-test Kanban pin. The baseline pin was supplied externally; the candidate pin is in `tests/conftest.py`. Both reported zero refused outside writes. Baseline 735 passed / 8 failed; candidate 796 passed / 8 failed. Both exited 1. JUnit comparison: every preexisting test kept its outcome. The full benchmark collection was not portable to this Windows host (`resource` unavailable).
- The eight existing failures were: Windows symlink privilege (`test_integration_mount`); two unavailable `fork` contexts (`test_r2`, `test_v020`); one missing `note` key (`test_review_fixes`); two missing `_cfg` attributes (`test_v021`, `test_v022`); two missing `agent.tool_result_classification` imports (`test_v022`, `test_v023`). They are not resolved by T1.
- **Isolation incident:** An earlier upstream baseline under a nested scratch `HERMES_HOME` resolved Kanban back to the real default board. That run was not an isolated verification result. After approval, a verified backup was taken and only the 213 identified fixture cards and linked rows were removed. No worker PID or worker start time was recorded. All seven board tables were empty, with `integrity_check` reporting `ok`, after cleanup and again after the guarded runs. The fork pins Kanban independently and tests that its resolved path belongs to the disposable directory.
- No changes to installed plugin source, shared AGY settings or gateway configuration. No real specialist dispatch, auth or model test was part of T1. No approval workflow has been installed. The fork is local, uncommitted, with no remote.
