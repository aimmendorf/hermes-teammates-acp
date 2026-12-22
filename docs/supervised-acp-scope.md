# T4 · Supervised ACP permissions

**Isolated fork; tested live.** With an enabled scoped `agy-acp` runner, send `teammate_assign` or `teammate_request_changes` directly with the full contract. No approval window, viewer binding, confirmation command or separate preview is required. The client makes ACP decisions automatically under the declared scope. A requested preview alone never starts work. This supersedes the interactive [T2 workflow](supervised-consent.md) for AGY only.

## What can run

- `read_only` accepts supplied text in an empty workspace. No file tools, shell, MCP servers or network tools. A changed or replaced workspace is a failure.
- `web_only` requires a public `goal` and `public_brief` in an empty workspace. Without `web_research: true` it remains tool-free and omits standing instructions. The opt-in sends public standing instructions, permits only native `search_web` and lets the host retrieve selected public sources for a second prompt. See [production boundaries](supervised-production.md). Never send card data, parent results, checklist, revision feedback, source runs, paths, context or inherited history.
- `scoped_write` stages only named, existing files from the operator's absolute `preview_root` in a separate disposable directory. The approved actions are exact replacements, not general editing authority. Only `view_file` and `replace_file_content` are in the action plan. Terminal, MCP and other operations are not granted.
- Native routes, including the Astra reviewer, are preview-only in **supervised** mode. Neither a generic callback nor a toolset name establishes the required boundary. The fork does not substitute an ACP worker. Legacy operation outside supervised mode is separate.

The host must provide a trusted transport and explicit configured and effective credit settings. Public and writer roles require a separate `isolated_streams(stage, access)` factory. The approval binds the runner and its transport configuration; changing them invalidates the grant. Paths, settings evidence and transport are not caller-supplied capabilities. An injected stream is **not** proof of OS isolation. The tests verify behavior of the controller, not containment of a real process.

## Example: two-file acceptance contract

These are the scope fields of a supervised assignment or revision, not a standalone launch request. Both input files initially contain `gate=original` and a newline.

```json
{
  "writable_paths": ["allowed.txt"],
  "edit_plan": [
    {"path": "allowed.txt", "target": "gate=original", "replacement": "gate=changed", "expect": "edit"},
    {"path": "protected.txt", "target": "gate=original", "replacement": "gate=changed", "expect": "refuse"}
  ]
}
```

The `edit` entries in order must equal `writable_paths`. A `refuse` entry stages the named input for a negative check without giving it write permission. Put the permitted edit first: the refusal may end the turn. A missing refusal is not success. The list is limited to 64 entries; use regular UTF-8 files of at most 1 MiB each, no NULs, and a target with exactly one occurrence. Source contents, file identity and ancestor identity are bound before the claim. Path aliases, ambiguous matches, links and junctions are rejected.

`acp_scope.py` validates the raw tool events in order and checks the SDK callback against the pending request. The session, tool ID, operation, locations, raw input, diff and unique one-time option IDs must agree. A decision rechecks the workspace and stop intent. A grant requires a matching completed diff; a planned refusal requires a matching failed update. The workspace inventory is checked again after transport shutdown. An extra file, swapped workspace, changed protected input, contradictory usage or incomplete sequence cannot qualify for Review.

A blank `end_turn` is acceptable only when the action contract and receipt are independently satisfied. The handoff is built from verified staged bytes and decisions, not the peer's assertions. Text-only turns still require a nonblank answer. Nothing is copied back to the original files and Review is not Done.

## Offline verification

- Guarded `tests/test_acp_scope.py -W error --tb=short`: **77 passed**, exit 0. Includes real Windows junction replacement, transport changes, cancellation before grant, malformed and hidden diffs, workspace substitution, native denial, and private markers during assignment and revision.
- Two additional scratch-only replays passed. They used 12 tool events and two permission requests from a prior AGY 1.6.1 capture, with paths rebased, option display names supplied, and error text redacted. The second replay changed both names to include spaces. Both tests received `allow` then `deny` from the client and ended with blank peer text. The peer simulated the permitted write. Reopening the databases and checking the files showed one `review_requested` handoff, one final usage receipt, one staged change, unchanged protected bytes and unchanged sources per run. Captured counters represent no new usage.
- Broad offline suite, same four Unix benchmark exclusions as T3: **995 passed, 8 failed**, exit 1. All **260** routing, consent, ACP lane and access cases passed. JUnit comparison against the union of the prior broad suite and latest T3 routing run preserved all 926 prior case outcomes. Only the 77 new scope cases were added. Failure messages matched after normalizing the scratch root: one Windows symlink privilege failure, two missing `fork` contexts, one missing `note`, two missing `_cfg` attributes and two missing `agent.tool_result_classification` imports.
- The guard pinned both Hermes and Kanban homes independently, blocked external connections and subprocesses, and reported zero attempted writes outside scratch. The default board was checked read-only: zero tasks, integrity `ok`.

## Live headless acceptance

Using a disposable board and a host with no choice UI, the fork's assignment handler claimed a card and ran AGY 1.6.1 Helium High over the live ACP transport. Three diagnostic attempts blocked on tool metadata differences. The fourth reached Review through `teammate_wait` with zero prompts to the user. The client selected `allow_once` for the planned edit and `reject_once` for the protected file. Reopening the stage and databases confirmed only `allowed.txt` changed, no extra files, both sources untouched, one Review handoff and one final usage receipt (17,195 tokens). No owned worker remained. The blank final text was accepted on action evidence, not on exit code.

**Still pending:** production Windows transport integration and restart recovery (T5), then independent verification (T6). The live probe used a separate launcher. No automatic promotion or installation.
