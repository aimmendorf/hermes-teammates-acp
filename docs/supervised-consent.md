# T2 • One approval, one Teammates attempt

**Local fork only. Not installed.** This is the offline consent milestone after [T1](supervised-preview.md). The default runner is absent. Without an enforceable runner the supervised roster remains preview-only; installing this code would not enable native or Antigravity execution.

**T2 historical flow, not the current AGY workflow.** In the [T4 fork](supervised-acp-scope.md), configured `agy-acp` assignments and revisions run directly under their scope policy. They do not use the viewer, a confirmation command or a human approval step.

## What is authorized

The operator approves one **specific attempt** on a named board and card. A reference is not a credential. The supervisor cannot confer approval through an assignment argument, card text, a parent result, or a slash-command string. No authorization crosses a process restart.

1. **Prepare.** A supervised `teammate_assign` or `teammate_request_changes` carries `preview: true` and `request_approval: true`, plus explicit `teammate`, `board`, `kanban_task`, `goal`, `time_limit_seconds` and `acceptance_check`. Revisions require `feedback`. Writers require `writable_paths` under the operator's root. No inherited history, implied task title, route override or extra tool arguments. A plain T1 preview still needs no board lookup.
2. **Confirm.** Only a pending preview can be opened with `/teammate-approve <preview_id>`. This is a synchronous command, not a model tool. The host must supply the matching session ID, session key and local platform. `ctx.ask_choice` must get an affirmative **Approve once** from the bound viewer. Decline, cancellation, no viewer, timeout, stale state or a dispatch exception cannot grant permission. No worker starts at confirmation.
3. **Consume.** Repeat the original inputs with `preview_id` instead of the two preparation flags. The matching session consumes the grant under a lock **before** attempting a claim. A changed request or failed attempt spends it. The five-minute deadline starts at preparation. A newer valid proposal for the same session, board and card replaces an older pending, in-dialog or approved proposal. A retry or backup requires its own decision.

The canonical proposal includes the role and variant, instructions, route, model, effort, access, requested tools, visibility, brief, feedback, file identities and content digests, board/card snapshot, quota (unknown), time limit and check. The card is checked for drift without forwarding its title, body, event history, comments or parent results. Only an explicit public brief is eligible for `web_only`. This gate does not classify whether user-supplied text is safe to disclose. The test runner is a local fixture; tools are empty. The real adapter must separately enforce the approved controls and construct the outbound prompt, not serialize the whole proposal.

## Mutation and failure boundaries

- A SQLite reservation serializes supervised launches across sessions using the same run ledger. Admission fails if a run is already in progress. A crash during admission can leave the `supervised_launch` marker in `meta`: stop and reconcile the card, ledger and worker before any recovery. There is no automatic retry.
- Normal work uses a lane-checked ready claim. For revisions, the installed Hermes API supports **`claim_review_task`**. The same lane moves directly from Review to running, without passing through an unclaimed Ready state. Only after that claim is revision feedback recorded. No fallback to a separate unguarded reopen. Successful fixtures use the existing ledger and Review handoff. A launch or feedback failure attempts to block the owned claim and record a terminal failure.
- Planning a chain with `start=false` grants nothing. `start=true` is rejected before card creation. Steering is disabled for supervised attempts. These checks cover this fork's supervised entry points, not unrelated Hermes, shell or board tools.
- Source snapshots detect drift, including a different file with identical bytes. They are not a filesystem sandbox. The board snapshot check and Hermes status/assignee claim are not one transaction against arbitrary external writers. A future runner must verify staged inputs at use, enforce the time limit, and check the negotiated model and actual permissions before sending anything.

## Evidence

Hermes 1.0.7 on Windows, isolated databases and a fake lifecycle. The host's own synchronous command dispatcher, choice API and viewer request resolver were exercised with an in-memory viewer, including rejection of a wrong-session response and a replay. No live viewer, identity verification beyond the session boundary, real worker, web access, model usage, gateway reload or independent specialist review was part of T2.

**Isolation requirement:** use a fresh disposable home and Kanban root, clear inherited board/database pins, and verify the resolved database before collection and again in each fixture. The local verification harness also refused network and subprocess use and audited Python writes and SQLite opens outside scratch. Do not run these against a live profile. Test selections passed to that guard:

```text
tests/test_consent.py --tb=short
tests/test_consent.py tests/test_routes.py --tb=short
--tb=line --ignore=tests/bench_slice1 --ignore=tests/bench_slice2 --ignore=tests/bench_slice3 --ignore=tests/bench_mechanics
```

| Guarded selection | Result | Exit |
| --- | --- | --- |
| T2 consent | 66 passed | 0 |
| T1 routing + T2 consent | 127 passed | 0 |
| Non-benchmark regression | 862 passed, 8 failed | 1 |

Compared JUnit cases by suite, class, parameterized name and occurrence against the T1 run: all 804 existing cases retained their outcome and failure message (after normalizing the disposable root name). All 66 additions passed. No missing cases, new skips or new failures. The eight unresolved failures are the Windows symlink privilege, two unsupported `fork` contexts, one missing `note`, two missing `_cfg` attributes and two missing `agent.tool_result_classification` imports. The four benchmark collections depend on Unix `resource` and were excluded on Windows. `git diff --check` passed. The guard logged zero attempts to write outside scratch. The separate read-only check of the live default board returned zero rows in all seven tables and `integrity_check=ok`.

## Implementation map

- `__init__.py` and `teammates_tools.py`: supervised command registration, schemas, session-bound tool and command entry points.
- `route_policy.py` and `teammates_consent.py`: single config snapshot per proposal, immutable binding, expiry, revalidation, claim and one-use dispatch.
- `teammates_service.py` and `teammates_store.py`: shared run registration, refusal of steering and chain auto-start, launch reservation and terminal failure receipts.
- `tests/test_consent.py`: assignment and revision round trips, negative cases, viewer bridge, races and failure recovery.

T3 (read-only ACP fixture and usage receipts) is separate. No change to live routing, `agy` settings or provider defaults is needed to inspect this milestone.
