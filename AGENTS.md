# AGENTS.md

Guidance for AI coding agents, and for people, working in this repository.

## What this is

Hermes Teammates adds an operator-defined roster of named subagents to Hermes Agent. It uses the public subagent lifecycle API for assignments, results, steering and bounded waits. A per-profile SQLite ledger records runs, and an optional Kanban lane hands finished work to review.

## Layout

- `plugin.yaml`: plugin metadata, settings schema and provided tools/hooks.
- `__init__.py`: lazy tool, hook and slash-command registration.
- `teammates_tools.py`: tool schemas, handlers and roster rendering.
- `teammates_service.py`: assignment, monitoring, results and Kanban handoff.
- `teammates_host.py`: Hermes lifecycle, session and host integration.
- `teammates_config.py` and `teammates_store.py`: settings validation and SQLite ledger.
- `skills/teammates-report-problem/SKILL.md`: the report-a-problem skill, registered by `__init__.py`. Its report headings must match `.github/ISSUE_TEMPLATE/bug_report.yml`.
- `skills/teammates-workflow/SKILL.md`: the working playbook skill (runs, chains, Review approval, routes and effort), registered by `__init__.py`. Keep it in step with the tools and the README's Compatibility table; `tests/test_workflow_skill.py` checks that the tools and error codes it names exist, that arguments it passes as `name=` exist, and that the limits it states match the schemas.
- `tests/`: isolated fixtures, regression tests and offline benchmark mechanics.
- `.github/workflows/ci.yml`: Windows and Ubuntu validation against the pinned Hermes tag.

## Setup and checks

CI pins Hermes `v1.0.8`. From this checkout in Bash (Git Bash on Windows), with a fresh sibling directory:

```bash
git clone --branch v1.0.8 --depth 1 https://github.com/NousResearch/hermes-agent.git ../hermes
(cd ../hermes && uv sync --frozen --no-dev && uv pip install pytest pytest-timeout agent-client-protocol pyyaml)
export HERMES_HOME="$(mktemp -d)"
if [[ "$OSTYPE" == msys* ]]; then
  HERMES_HOME="$(cygpath -am "$HERMES_HOME")"
  export TEAMMATES_WINDOWS_JOB_TESTS=1
fi
export HERMES_KANBAN_HOME="$HERMES_HOME" HERMES_DISABLE_LAZY_INSTALLS=1 PYTHONUTF8=1
uv run --project ../hermes --no-sync hermes plugins validate --install-deps .
uv run --project ../hermes --no-sync python -m pytest -q -p no:cacheprovider \
  tests/test_acp_*.py tests/test_bifrost.py tests/test_consent.py tests/test_quota_snapshot.py \
  tests/test_routes.py tests/test_workflow_skill.py tests/test_lane_hint.py tests/test_service.py \
  tests/test_v140_full_results.py tests/test_v160_board.py
```

CI also rejects self-updaters and runtime code downloads. The historical `bench` tests require their own
approved Hermes commits and fixtures; they are not part of the fork's CI suite.

## Rules

- Keep each change small and focused: one change per PR.
- Don't bump versions, create tags, or add CHANGELOG release headings. Maintainers cut releases.
- No generated bundles are committed; this Python plugin has no bundle build step.
- Never add self-updating code or runtime dependency/code downloads.
- Tests must use fake lifecycle fixtures and temporary storage; do not make billed model calls.
- Inspect existing teammate runs before reproducing; get the user's approval before starting a paid run.
- Preserve profile/conversation ownership, toolset narrowing and Kanban review handoff.
- Never commit secrets, tokens, real user data, or machine-specific paths.
- Tests use a temporary `HERMES_HOME`, never a real one.

## Filing issues

- Search first: `gh issue list -R aimmendorf/hermes-teammates-acp --state all --search "<key words>"`.
- Use the bug form headings: What happened, What you expected, Steps to reproduce, Plugin version, Hermes version, Where it happened, Operating system, Diagnostics, Relevant log lines.
- Maintainers filing from the CLI always pass labels: `--label bug,triage-pending` (or `triaged` once triaged), plus `agent-drafted` when an agent wrote it.

## Security

Report vulnerabilities privately: https://github.com/aimmendorf/hermes-teammates-acp/security/advisories/new
