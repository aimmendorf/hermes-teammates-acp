"""Exercise the supervised launch boundary against a real disposable board."""

import json
from types import SimpleNamespace
from contextlib import nullcontext

import pytest


def test_transport_binding(desk, monkeypatch):
    from hermes_teammates import win_transport

    fake = object()
    monkeypatch.setattr(win_transport, "discover", lambda: fake)
    desk.rig.host.bind_runners()
    assert desk.rig.host.acp.transport is fake
    assert desk.rig.host.reviewer is not None


def test_preclaim_crash_releases_own_marker_only(desk):
    from hermes_teammates.recovery import reservation

    plan = desk.stage()
    with desk.rig.store() as store:
        intent = reservation(desk.rig.service, plan)
        intent["birth"] = 0
        assert store.reserve_supervised("tm_dead", intent)
    desk.rig.service.recover()
    with desk.rig.store() as store:
        assert store.reserve_supervised("tm_next", reservation(desk.rig.service, plan))
    desk.rig.service.recover()
    with desk.rig.store() as store:
        assert not store.reserve_supervised("tm_extra")
    assert not desk.snapshot()["task_runs"]


def test_crash_after_claim_before_admission(desk):
    from hermes_teammates.recovery import reservation

    intent = reservation(desk.rig.service, desk.stage())
    intent["birth"] = 0
    with desk.rig.store() as store:
        assert store.reserve_supervised("tm_dead", intent)
    with desk.rig.host.connection(board="check-board") as db:
        assert desk.rig.host.claim_task(
            db, desk.card, claimer="hermes-teammates:tm_dead", ttl_seconds=240, expect_assignee="teammates"
        )
    desk.rig.service.recover()
    with desk.rig.host.connection(board="check-board") as db:
        assert desk.rig.host.get_task(db, desk.card).status == "blocked"
    assert len(desk.snapshot()["task_runs"]) == 1


@pytest.mark.parametrize("bad", ["", "tool", "wrong", "incomplete"])
def test_native_context_review(desk, bad, no_agy_boot):
    from hermes_teammates.context_review import ContextReview

    calls = []

    def stream(**kw):
        calls.append(kw)
        response = SimpleNamespace(
            output_text="Review result.",
            model="example",
            usage=None,
            status="incomplete" if bad == "incomplete" else "completed",
            output=[
                SimpleNamespace(
                    type="function_call" if bad == "tool" else "message",
                    role="assistant",
                    status="completed",
                    content=[SimpleNamespace(type="output_text", text="Review result.")],
                )
            ],
        )
        return nullcontext([SimpleNamespace(type="response.completed", response=response)])

    client = SimpleNamespace(responses=SimpleNamespace(create=stream), close=lambda: None)
    client.with_options = lambda **kw: client

    def resolve(provider, model, raw_codex):
        assert provider == "openai-codex" and model == "example" and raw_codex
        return client, "wrong" if bad == "wrong" else model

    desk.rig.host.reviewer = ContextReview(resolve)
    params = dict(context="--- a/foo\n+++ b/foo\n@@ excerpt")
    proposal = desk.stage(**params)
    assert proposal.get("approval") == "pending", proposal
    ref = proposal["preview_id"]
    assert desk.choose(ref)["ok"]
    run = desk.call(preview_id=ref, **params)
    assert run["ok"], run
    wait = desk.tools.handler("teammate_wait", lambda: desk.rig.service)
    result = json.loads(wait(dict(run_ids=[run["run_id"]], wait_seconds=5), session_id="owner"))["done"][0]
    assert result["kanban_outcome"] == ("blocked" if bad else "review"), result
    assert not desk.rig.lifecycle.requests
    if bad == "wrong":
        assert not calls
    else:
        (request,) = calls
        assert request["tools"] == [] and request["tool_choice"] == "none" and not request["store"]
        assert "excerpt" in str(request["input"]) and "PRIVATE" not in str(request)


@pytest.mark.parametrize("mode", ["stop", "timeout", "loss", "grace", "abort"])
def test_owned_windows_process_tree(mode, tmp_path):
    import os
    from pathlib import Path
    import subprocess
    import sys
    import time

    if sys.platform != "win32" or os.environ.get("TEAMMATES_WINDOWS_JOB_TESTS") != "1":
        pytest.skip("opt into disposable Win32 process creation with TEAMMATES_WINDOWS_JOB_TESTS=1")
    import psutil

    helper = Path(__file__).resolve().with_name("windows_job_probe.py")
    result = subprocess.run(
        [sys.executable, "-B", str(helper), mode],
        cwd=tmp_path,
        timeout=20,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    child, grandchild = json.loads(result.stdout)
    assert child != grandchild
    # Kernel termination on the last handle close is asynchronous.
    end = time.monotonic() + 4
    while any(psutil.pid_exists(p) for p in [child, grandchild]) and time.monotonic() < end:
        time.sleep(0.05)
    assert not psutil.pid_exists(child) and not psutil.pid_exists(grandchild)


def test_restart_reconciles_before_first_tool(desk, plugin, monkeypatch):
    from hermes_teammates.teammates_host import HermesHost
    from hermes_teammates.recovery import reservation

    intent = reservation(desk.rig.service, desk.stage())
    intent["birth"] = 0
    with desk.rig.store() as store:
        assert store.reserve_supervised("tm_dead", intent)
    with desk.rig.host.connection(board="check-board") as db:
        assert desk.rig.host.claim_task(
            db, desk.card, claimer="hermes-teammates:tm_dead", ttl_seconds=240, expect_assignee="teammates"
        )
    monkeypatch.setattr(HermesHost, "store_factory", staticmethod(desk.rig.store))
    ctx = SimpleNamespace(
        get_config=desk.rig.raw.get, register_tool=lambda **kw: None, register_command=lambda *a, **kw: None
    )
    plugin.register(ctx)
    with desk.rig.host.connection(board="check-board") as db:
        assert desk.rig.host.get_task(db, desk.card).status == "blocked"
    assert len(desk.snapshot()["task_runs"]) == 1


def _context_roster(desk):
    from pathlib import Path
    from hermes_teammates.context_review import ContextReview
    from hermes_teammates.teammates_host import load_roster_file

    roles, error, _ = load_roster_file(str(Path(__file__).resolve().parents[1] / "teammates.preview.yaml"))
    assert not error
    desk.rig.raw["teammates"] = roles
    desk.rig.host.reviewer = ContextReview(lambda *a, **kw: pytest.fail("Unexpected resolution"))
    return roles


def test_only_opted_in_context_roles_are_automatic(desk):
    roles = _context_roster(desk)
    desk.rig.host.ctx.ask_choice = None
    result = desk.rig.service.roster("owner", include_runs=False)
    assert not result["config_errors"]
    native = {r["name"]: r for r in result["teammates"] if r["route"] == "openai-codex"}
    expected = {"reviewer", "architect_backup", "debugger_backup"}
    assert {name for name, row in native.items() if row.get("admission") == "automatic"} == expected
    for name in expected:
        row = native[name]
        assert not row["preview_only"] and not row["launch_toolsets"] and not row["unsupported"]
        assert row["access"] == "read_only" and row["model"] == "gpt-6.3-astra"
    assert native["developer_complex_backup"]["preview_only"]
    roles["reviewer"].pop("automatic_context")
    row = desk.rig.service.roster("owner", teammate="reviewer")["teammates"][0]
    assert row["preview_only"]


def test_codex_writer_refused_before_claim(desk, tmp_path, project_repo):
    _context_roster(desk)
    project = tmp_path / "project"
    project.mkdir()
    target = project / "sample.py"
    target.write_bytes(b"x = 1\n")
    args = {"teammate": "developer_complex_backup", "source_root": project_repo(project),
            "writable_paths": [target.name]}
    before = desk.snapshot()
    assert desk.call(**args)["error"] == "preview_only"
    preview = desk.stage(**args)
    assert preview["preview_only"] and not preview["dispatched"] and "preview_id" not in preview
    assert desk.snapshot() == before and target.read_bytes() == b"x = 1\n"
    assert not desk.rig.lifecycle.requests and not desk.prompts


@pytest.mark.parametrize("change", [{"automatic_context": "true"}, {"route": "agy-acp"},
                                    {"access": "scoped_write"}, {"toolsets": ["file"]},
                                    {"reasoning_effort": "high"}])
def test_context_opt_in_rejects_ineligible_definitions(desk, change):
    before = desk.snapshot()
    _context_roster(desk)["reviewer"].update(change)
    assert desk.call(teammate="reviewer", context="Excerpt")["error"] == "config_error"
    assert desk.snapshot() == before and not desk.prompts and not desk.rig.lifecycle.requests


def test_context_policy_cannot_be_injected_or_replayed_after_drift(desk):
    roles = _context_roster(desk)
    before = desk.snapshot()
    args = {"teammate": "reviewer", "context": "Excerpt"}
    preview = desk.stage(**args)
    assert preview["approval"] == "policy" and not preview["dispatched"]
    assert not desk.choose(preview["preview_id"])["ok"] and not desk.prompts
    roles["reviewer"].pop("automatic_context")
    assert desk.call(**args, preview_id=preview["preview_id"])["error"] == "stale_preview"
    assert desk.call(**args, automatic_context=True)["error"] == "invalid_preview"
    assert desk.call(**args)["error"] == "preview_only"
    assert desk.stage(**args)["approval"] == "pending"
    assert desk.snapshot() == before and not desk.prompts and not desk.rig.lifecycle.requests


def test_unverified_reviewer_cannot_inherit_automatic_policy(desk):
    from hermes_teammates.context_review import ContextReview

    class OtherRunner(ContextReview):
        pass

    _context_roster(desk)
    before = desk.snapshot()
    desk.rig.host.reviewer = OtherRunner(desk.rig.host.reviewer.resolver)
    assert desk.call(teammate="reviewer", context="Excerpt")["error"] == "preview_only"
    assert desk.snapshot() == before and not desk.prompts


@pytest.mark.parametrize("role", ["reviewer", "architect_backup", "debugger_backup"])
def test_roster_reviewer_uses_only_supplied_context(desk, role):
    """Real Responses SDK encoding/decoding over an in-memory, non-network test transport."""
    import httpx
    import openai
    from hermes_teammates.context_review import ContextReview

    roles = _context_roster(desk)
    desk.rig.host.features = lambda: {"route": None, "reasoning_effort": False}
    desk.args["teammate"] = role
    desk.rig.host.ctx.ask_choice = None  # No viewer or confirmation channel.
    model = roles[role]["model"]
    requests = []

    def receive(request):
        body = json.loads(request.content)
        requests.append(body)
        # Minimal synthetic event sequence for the SDK stream parser.
        response: dict = dict(
            id="resp_fixture",
            object="response",
            model=model,
            created_at=1,
            status="completed",
            usage=dict(
                input_tokens=11,
                output_tokens=7,
                total_tokens=18,
                input_tokens_details=dict(cached_tokens=2),
                output_tokens_details=dict(reasoning_tokens=3),
            ),
            output=[
                dict(
                    id="msg_fixture",
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[dict(type="output_text", text="Fixture review.", annotations=[])],
                )
            ],
        )
        events = [
            dict(
                type="response.created",
                sequence_number=0,
                response=dict(response, status="in_progress", output=[]),
            ),
            dict(
                type="response.output_item.done",
                sequence_number=1,
                output_index=0,
                item=response["output"][0],
            ),
            dict(type="response.completed", sequence_number=2, response=dict(response, output=None)),
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(
                "event: " + item["type"] + "\ndata: " + json.dumps(item) + "\n\n" for item in events
            ),
        )

    def resolve(provider, model, raw_codex):
        assert raw_codex and provider == "openai-codex"
        return openai.OpenAI(
            api_key="test-fixture",
            base_url="https://fixture.invalid",
            http_client=httpx.Client(transport=httpx.MockTransport(receive)),
        ), model

    desk.rig.host.reviewer = ContextReview(resolve)
    params = dict(context="--- a/example\n+++ b/example\n@@ excerpt")
    before = desk.snapshot()
    if role == "reviewer":
        assert "preview_id" not in desk.stage()
        assert not desk.call()["ok"]
    proposal = desk.stage(**params)
    assert not proposal.get("dispatched") and not requests and desk.snapshot() == before
    result = desk.call(**params)
    assert result.get("ok"), result
    wait = desk.tools.handler("teammate_wait", lambda: desk.rig.service)
    row = json.loads(wait(dict(run_ids=[result["run_id"]], wait_seconds=10), session_id="owner"))["done"][0]
    assert row["kanban_outcome"] == "review" and row["summary"] == "Fixture review.", row
    assert row["tokens_total"] == 18 and row["tokens_cache_read"] == 2 and row["tokens_input"] == 9
    assert row["usage_source"] == "final" and row["usage_issue"] is None
    assert row["tokens_cache_write"] is None and row["tokens_reasoning"] == 3
    (sent,) = requests
    assert (
        sent["model"] == model
        and sent["tools"] == []
        and sent["tool_choice"] == "none"
        and sent["store"] is False
    )
    assert "excerpt" in str(sent) and "PRIVATE" not in str(sent) and not desk.rig.lifecycle.requests
    assert proposal["approval"] == "policy" and not desk.prompts
    assert roles[role]["instructions"] in sent["instructions"]
    if role == "reviewer":
        revision = desk.call(name="teammate_request_changes", feedback="Recheck the excerpt.", **params)
        assert revision.get("ok"), revision
        reply = wait({"run_ids": [revision["run_id"]], "wait_seconds": 10}, session_id="owner")
        assert json.loads(reply)["done"][0]["kanban_outcome"] == "review"
        assert len(requests) == 2 and not desk.prompts
        assert json.loads(requests[-1]["input"][0]["content"])["feedback"] == "Recheck the excerpt."


@pytest.mark.parametrize("change, issue", [
    ({"total_tokens": 19}, "invalid_final"),
    ({"cached_tokens": 12}, "invalid_final"),
    ({"reasoning_tokens": 8}, "invalid_final"),
    ({"cached_tokens": None}, "incomplete"),
    ({"reasoning_tokens": None}, "incomplete"),
    ({"cached_tokens": 0, "reasoning_tokens": 0}, None),
])
def test_responses_usage_validation(change, issue):
    from hermes_teammates.context_review import _ResponsesUsage

    usage = SimpleNamespace(
        input_tokens=11, output_tokens=7, total_tokens=change.get("total_tokens", 18),
        input_tokens_details=SimpleNamespace(cached_tokens=change.get("cached_tokens", 2)),
        output_tokens_details=SimpleNamespace(reasoning_tokens=change.get("reasoning_tokens", 3)),
    )
    receipt = _ResponsesUsage(usage).receipt()
    assert receipt["usage_issue"] == issue
    if issue == "invalid_final":
        assert receipt["usage_source"] == "missing" and "tokens_total" not in receipt
    else:
        assert receipt["usage_source"] == "final" and receipt["tokens_total"] == 18
        assert receipt["tokens_cache_write"] is None


def test_credit_config_requires_literal_false(tmp_path):
    from hermes_teammates.win_transport import settings
    from hermes_teammates.acp_lifecycle import Refused

    path = tmp_path / "settings.json"
    for bad in (
        "{}",
        '{"useG1Credits":0}',
        '{"useG1Credits":true}',
        '{"useG1Credits":true,"useG1Credits":false}',
    ):
        path.write_text(bad)
        with pytest.raises(Refused):
            settings(path)
    path.write_text('{"useG1Credits": false}')
    assert settings(path) == path.read_bytes()
