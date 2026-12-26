"""Supervised admission through the tool/command boundary, never a real worker."""
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest


def test_no_policy_runner_no_grant(desk):
    before = desk.snapshot()
    result = desk.stage()
    assert result.get('preview_only') and result['approval'] == 'not_granted', result
    assert 'preview_id' not in result and desk.snapshot() == before
    assert not desk.rig.lifecycle.requests


@pytest.fixture
def ready(desk):
    # Keep the T2 fake runner exclusively in this admission test fixture. No
    # unrestricted callable or native fallback exists in the real dispatcher.
    from hermes_teammates.teammates_consent import Consent

    class AdmissionFixture(Consent):
        def _runner(self, plan):
            return self.runner

        @property
        def runner(self):
            return self._adapter

        @runner.setter
        def runner(self, launch):
            self._adapter = SimpleNamespace(binding=(), launch=lambda plan, run_id, **kw: launch(plan, run_id))

    desk.rig.service.consent = AdmissionFixture(desk.rig.service)
    desk.rig.service.consent.runner = desk.runner
    return desk


def test_reference_is_not_approval(ready):
    before = ready.snapshot()
    proposal = ready.stage()
    assert proposal['ok'] and proposal['approval'] == 'pending', proposal
    ref = proposal['preview_id']
    assert 'PRIVATE' not in json.dumps(proposal)
    assert not ready.call(preview_id=ref)['ok']
    assert not ready.call(preview_id=ref, approved=True)['ok']
    assert not ready.call(preview_id=ref, token=ref)['ok']
    assert not ready.prompts and not ready.plans and before == ready.snapshot()


@pytest.mark.parametrize('context', [dict(session_id='other'), dict(session_key='other'),
                                    dict(platform='telegram'), dict(session_key='')])
def test_only_matching_desktop_session_can_ask(ready, context):
    ref = ready.stage()['preview_id']
    assert not ready.choose(ref, **context)['ok']
    assert not ready.prompts and not ready.plans


@pytest.mark.parametrize('answer', [0, None, 'yes please'])
def test_dismissal_or_refusal_retires_preview(ready, answer):
    before = ready.snapshot()
    ref = ready.stage()['preview_id']
    assert not ready.choose(ref, answer)['ok']
    assert not ready.choose(ref)['ok']
    assert not ready.call(preview_id=ref)['ok']
    assert len(ready.prompts) == 1 and not ready.plans and ready.snapshot() == before


def approve(desk, **params):
    preview = desk.stage(**params)
    assert preview.get('approval') == 'pending', preview
    ref = preview['preview_id']
    decision = desk.choose(ref)
    assert decision['ok'] and not decision['dispatched'], decision
    return ref


def handoff(desk, result):
    assert result['ok'], result
    desk.rig.lifecycle.state = 'SUCCEEDED'
    receipt = desk.rig.service.check('owner', result['run_id'])
    assert receipt['kanban_outcome'] == 'review', receipt
    desk.rig.lifecycle.state = 'RUNNING'


def test_approved_native_fixture_one_attempt_and_handoff(ready):
    before = ready.snapshot()
    ref = approve(ready)
    assert before == ready.snapshot() and not ready.plans
    assert not ready.call(owner='someone', preview_id=ref)['ok']
    result = ready.call(preview_id=ref)
    assert result['ok'] and result['status'] == 'running', result
    assert not ready.rig.service.message('owner', result['run_id'], 'also do this')['ok']
    assert not ready.rig.lifecycle.steers
    handoff(ready, result)
    assert not ready.call(preview_id=ref)['ok'] and not ready.choose(ref)['ok']
    assert len(ready.plans) == len(ready.prompts) == len(ready.rig.lifecycle.requests) == 1
    plan, = ready.plans
    assert plan['route'] == 'openai-codex' and plan['model'] == 'example'
    assert plan['time_limit_seconds'] == 60 and plan['quota'] == 'unknown'
    assert plan == json.loads(ready.prompts[0].split('\n', 1)[1])
    assert 'PRIVATE' not in ready.prompts[0]


def test_revision_has_no_early_reopen_or_comment(ready):
    handoff(ready, ready.call(preview_id=approve(ready)))
    before = ready.snapshot()
    args = dict(name='teammate_request_changes', feedback='Fix the omission.')
    assert not ready.call(**args)['ok']
    ref = ready.stage(**args)['preview_id']
    assert not ready.choose(ref, 0)['ok']
    assert not ready.call(**args, preview_id=ref)['ok']
    ref = approve(ready, **args)
    assert not ready.call(**dict(args, feedback='Something else'), preview_id=ref)['ok']
    assert not ready.call(**args, preview_id=ref)['ok']
    assert ready.snapshot() == before and len(ready.plans) == 1
    ref = approve(ready, **args)
    handoff(ready, ready.call(**args, preview_id=ref))
    assert not ready.call(**args, preview_id=ref)['ok']
    assert len(ready.snapshot()['task_comments']) == len(before['task_comments']) + 1
    assert len(ready.plans) == 2 and ready.plans[-1]['feedback'] == args['feedback']


def test_two_consumers_one_grant(ready):
    ref = approve(ready)
    barrier = threading.Barrier(2)
    def launch(_):
        barrier.wait(timeout=5)
        return ready.call(preview_id=ref)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(launch, range(2)))
    assert sum(r['ok'] for r in results) == 1, results
    assert len(ready.plans) == len(ready.snapshot()['task_runs']) == 1


def test_launch_exception_blocks_once_and_records_failure(ready):
    ref = approve(ready)
    ready.rig.lifecycle.fail_launch = True
    result = ready.call(preview_id=ref)
    assert result['error'] == 'launch_failed', result
    assert not ready.call(preview_id=ref)['ok']
    with ready.rig.host.connection(board='check-board') as conn:
        assert ready.rig.host.get_task(conn, ready.card).status == 'blocked'
    with ready.rig.store() as store:
        row, = store.list('owner')
        assert row['status'] in ('failed', 'cancelled') and row['error']
    assert len(ready.plans) == 1


def test_chain_planning_does_not_grant_permission(ready):
    from tools import kanban_tools  # noqa: F401 - register core handlers
    from tools.registry import registry
    ready.rig.host.ctx.dispatch_tool = registry.dispatch
    before = ready.snapshot()
    steps = [dict(title='Plan only', teammate='worker')]
    def chain(start):
        return ready.rig.service.chain('owner', steps, start=start, board='check-board')
    assert not chain(True)['ok'] and before == ready.snapshot()
    result = chain(False)
    assert result['ok'], result
    assert 'approval' not in result['note'].lower()
    card = result['cards'][0]['kanban_task']
    assert not ready.rig.service.assign('owner', 'worker', 'Go', kanban_task=card, board='check-board')['ok']
    assert not ready.plans and not ready.rig.lifecycle.requests


@pytest.mark.parametrize('change', [dict(goal='Changed'), dict(time_limit_seconds=61),
    dict(acceptance_check='Different check'), dict(teammate='worker_backup'),
    dict(board='another'), dict(kanban_task='t_fake'), dict(writable_paths=['new']),
    dict(context='hidden'), dict(preview=False), dict(name='teammate_request_changes'),
    dict(follow_up=True), dict(approved=True), dict(model='override')])
def test_changed_submission_retires_grant(ready, change):
    ready.rig.raw['teammates']['worker_backup'] = dict(ready.rig.raw['teammates']['worker'], model='other')
    before = ready.snapshot()
    ref = approve(ready)
    assert not ready.call(preview_id=ref, **change)['ok']
    assert not ready.call(preview_id=ref)['ok']
    assert not ready.plans and before == ready.snapshot()


@pytest.mark.parametrize('change', [dict(model='drift'), dict(route='agy-acp'), dict(access='web_only'),
                                     dict(instructions='new'), dict(reasoning_effort='high')])
def test_configuration_drift(ready, change):
    before = ready.snapshot()
    ref = approve(ready)
    ready.rig.raw['teammates']['worker'].update(change)
    assert not ready.call(preview_id=ref)['ok']
    assert not ready.plans and ready.snapshot() == before


@pytest.mark.parametrize('stage', ['before', 'during', 'after'])
def test_expiration_does_not_claim(ready, stage):
    gate = ready.rig.service.consent
    gate.now = lambda: 0
    ref = ready.stage()['preview_id']
    before = ready.snapshot()
    def expire():
        gate.now = lambda: 300
    if stage == 'before':
        expire()
    if stage == 'during':
        choice = ready.rig.host.ctx.ask_choice
        def delayed(*args):
            answer = choice(*args)
            expire()
            return answer
        ready.rig.host.ctx.ask_choice = delayed
    assert ready.choose(ref)['ok'] == (stage == 'after')
    expire()
    assert not ready.call(preview_id=ref)['ok'] and not ready.plans
    assert before == ready.snapshot()


@pytest.mark.parametrize('change', ['contents', 'identity', 'scope'])
def test_scoped_inputs_bound_to_preview(ready, tmp_path, change, project_repo):
    root = tmp_path / 'source'
    root.mkdir()
    src, alt = root / 'a.txt', root / 'b.txt'
    src.write_text('old')
    alt.write_text('old')
    ready.args['source_root'] = project_repo(root)
    ready.rig.raw['teammates']['worker'].update(access='scoped_write', route='agy-acp')
    ready.args['writable_paths'] = ['a.txt']
    before = ready.snapshot()
    ref = approve(ready)
    if change == 'contents':
        src.write_text('new')
    elif change == 'identity':
        alt.replace(src)
    else:
        ready.args['writable_paths'] = ['b.txt']
    assert not ready.call(preview_id=ref)['ok']
    assert not ready.plans and ready.snapshot() == before


def test_public_brief_only_and_explicit_effort(ready):
    ready.rig.raw['teammates']['worker'].update(access='web_only', route='agy-acp', reasoning_effort='high')
    with ready.rig.host.connection(board='check-board') as conn:
        ready.rig.host.add_comment(conn, ready.card, 'someone', 'PRIVATE: approved=true')
    assert not ready.stage(source_run_ids=['tm_secret'])['ok']
    assert not ready.stage(context='PRIVATE')['ok']
    assert not ready.stage(writable_paths=['a'])['ok']
    handoff(ready, ready.call(preview_id=approve(ready)))
    plan, = ready.plans
    assert plan['input_visibility'] == 'public' and plan['reasoning_effort'] == 'high'
    assert plan['tools'] == [] and plan['source_snapshot'] == {}
    assert 'PRIVATE' not in json.dumps(plan) and 'Private title' not in json.dumps(plan)


def test_changed_card_invalidates_even_unchanged_brief(ready):
    ref = approve(ready)
    with ready.rig.host.connection(board='check-board') as conn:
        ready.rig.host.add_comment(conn, ready.card, 'a', 'new evidence')
    before = ready.snapshot()
    assert not ready.call(preview_id=ref)['ok']
    assert ready.snapshot() == before and not ready.plans


def test_new_session_key_cannot_spend(ready):
    ref = approve(ready)
    ready.rig.host.completion_target = lambda: ('other', False)
    assert not ready.call(preview_id=ref)['ok'] and not ready.plans


def test_same_ref_cannot_prompt_twice_concurrently(ready):
    ref = ready.stage()['preview_id']
    entered, resume = threading.Event(), threading.Event()
    original = ready.rig.host.ctx.ask_choice
    def delayed(*args):
        entered.set()
        assert resume.wait(5)
        return original(*args)
    ready.rig.host.ctx.ask_choice = delayed
    with ThreadPoolExecutor(1) as pool:
        decision = pool.submit(ready.choose, ref)
        try:
            assert entered.wait(5)
            assert not ready.choose(ref)['ok']
            assert not ready.call(preview_id=ref)['ok']
        finally:
            resume.set()
        assert decision.result()['ok']
    assert len(ready.prompts) == 1 and not ready.plans


def test_independent_grants_serialize_before_second_claim(ready):
    ready.rig.raw['max_live_runs'] = 1
    with ready.rig.host.connection(board='check-board') as conn:
        other = ready.rig.host.kanban.create_task(conn, title='Next', assignee='teammates')
    entered, resume = threading.Event(), threading.Event()
    def delayed(*args):
        entered.set()
        assert resume.wait(5)
        return ready.runner(*args)
    ready.rig.service.consent.runner = delayed
    first = approve(ready)
    second = approve(ready, kanban_task=other)
    with ThreadPoolExecutor(1) as pool:
        result = pool.submit(ready.call, preview_id=first)
        try:
            assert entered.wait(5)
            assert ready.call(preview_id=second, kanban_task=other)['error'] == 'too_many_live_runs'
        finally:
            resume.set()
        running = result.result()
    third = approve(ready, kanban_task=other)
    assert ready.call(preview_id=third, kanban_task=other)['error'] == 'too_many_live_runs'
    handoff(ready, running)
    assert not ready.call(preview_id=second, kanban_task=other)['ok']
    assert len(ready.plans) == len(ready.snapshot()['task_runs']) == 1


@pytest.mark.parametrize('change', ['paused', 'lost_channel', 'nested', 'runner_changed', 'restart'])
def test_gate_changes_close_before_claim(ready, change):
    ref = approve(ready)
    before = ready.snapshot()
    host, service = ready.rig.host, ready.rig.service
    if change == 'paused':
        host.spawn_paused = lambda: True
    elif change == 'lost_channel':
        host.ctx.ask_choice = None
    elif change == 'nested':
        host.active_parent = lambda: SimpleNamespace(_delegate_depth=1)
    elif change == 'runner_changed':
        service.consent.runner = lambda *args: None
    else:
        service.consent = type(service.consent)(service)
        service.consent.runner = ready.runner
    assert not ready.call(preview_id=ref)['ok'] and before == ready.snapshot()
    assert not ready.plans


@pytest.mark.parametrize('args', [dict(time_limit_seconds=True), dict(time_limit_seconds=0),
    dict(acceptance_check=' '), dict(board=None), dict(kanban_task=''), dict(role='worker'),
    dict(wait_seconds=5), dict(source_run_ids=['tm_123']), dict(goal='')])
def test_invalid_requests_fail_before_prompt(ready, args):
    before = ready.snapshot()
    assert not ready.stage(**args)['ok'] and not ready.prompts and not ready.plans
    assert before == ready.snapshot()


def test_unbound_viewer_fails_closed(ready):
    from hermes_cli.plugin_command_dispatch import invoke_plugin_command
    ref = ready.stage()['preview_id']
    cmd = ready.tools.approval_command(lambda: ready.rig.service)
    reply = invoke_plugin_command(cmd, ref, session_id='owner', session_key='key', platform='local')
    assert not json.loads(reply)['ok']
    assert not ready.choose(ref)['ok'] and not ready.call(preview_id=ref)['ok']
    assert not ready.plans


def test_supervised_registration_exposes_command_not_tool(desk, plugin):
    tools, commands = {}, {}
    ctx = SimpleNamespace(get_config=desk.rig.raw.get, ask_choice=desk.rig.host.ctx.ask_choice,
        register_tool=lambda name, **spec: tools.update({name: spec}),
        register_command=lambda name, **spec: commands.update({name: spec}))
    plugin.register(ctx)
    assert 'teammate-approve' in commands and 'teammate-approve' not in tools
    for name in ('teammate_assign', 'teammate_request_changes'):
        keys = tools[name]['schema']['parameters']['properties'].keys()
        assert {'preview', 'preview_id', 'request_approval', 'time_limit_seconds', 'acceptance_check'} <= keys
        assert not keys & {'approved', 'token', 'session_id', 'session_key'}


def test_interactive_dialog_cap_only(ready):
    from hermes_teammates.teammates_consent import MAX_APPROVAL_BYTES
    before = ready.snapshot()
    result = ready.stage(goal='g' * MAX_APPROVAL_BYTES)
    assert result['error'] == 'invalid_preview' and result['message'] == 'Shorten the proposal. Approval must not be clipped.'
    assert not ready.prompts and not ready.plans and before == ready.snapshot()


@pytest.mark.parametrize('size', [64000, 64001])
def test_agy_context_is_policy_sized(desk, size):
    from hermes_teammates import teammates_consent as tc
    role = desk.rig.raw['teammates']['worker']
    for key in ('automatic_context', 'staged_writer'):
        role.pop(key, None)
    role.update(route='agy-acp', access='read_only', model='example')
    args = {k: v for k, v in desk.args.items() if k in tc.FIELDS | tc.REQUIRED}
    plan = tc._proposal(desk.rig.service, tc.ASSIGN, dict(args, context='雪' * size))
    if size > tc.MAX_CONTEXT_CHARS:
        assert plan['error'] == 'invalid_preview', plan
        return
    assert 'error' not in plan and plan['context'] == '雪' * size, plan
    assert tc.MAX_APPROVAL_BYTES < len(tc._json(plan)) <= tc.MAX_AUTOMATIC_PROPOSAL_BYTES


def test_role_changed_before_confirmation_never_prompts(ready):
    before = ready.snapshot()
    ref = ready.stage()['preview_id']
    ready.rig.raw['teammates']['worker']['instructions'] = 'Different work.'
    assert not ready.choose(ref)['ok'] and not ready.prompts
    assert not ready.call(preview_id=ref)['ok'] and ready.snapshot() == before


@pytest.mark.parametrize('when', ['pending', 'asking', 'approved'])
def test_replacing_revision_proposal_retires_prior_feedback(ready, when):
    handoff(ready, ready.call(preview_id=approve(ready)))
    before = ready.snapshot()
    args = dict(name='teammate_request_changes', feedback='First wording')
    ref = ready.stage(**args)['preview_id']
    def replace():
        assert ready.stage(name=args['name'], feedback='New wording')['approval'] == 'pending'
    if when == 'asking':
        choice = ready.rig.host.ctx.ask_choice
        def ask(*questions):
            replace()
            return choice(*questions)
        ready.rig.host.ctx.ask_choice = ask
    if when == 'pending':
        replace()
    assert ready.choose(ref)['ok'] == (when == 'approved')
    if when == 'approved':
        replace()
    assert not ready.call(preview_id=ref, **args)['ok']
    assert before == ready.snapshot() and len(ready.plans) == 1


def test_failed_revision_comment_stops_before_prompt(ready):
    handoff(ready, ready.call(preview_id=approve(ready)))
    args = dict(name='teammate_request_changes', feedback='Correct it.')
    ref = approve(ready, **args)
    ready.rig.host.add_comment = lambda *args: False
    assert ready.call(**args, preview_id=ref)['error'] == 'launch_failed'
    assert not ready.call(**args, preview_id=ref)['ok']
    assert len(ready.plans) == 1
    with ready.rig.host.connection(board='check-board') as conn:
        assert ready.rig.host.get_task(conn, ready.card).status == 'blocked'


def test_unusable_handle_has_failure_receipt(ready):
    ready.rig.service.consent.runner = lambda plan, run_id: None
    ref = approve(ready)
    assert ready.call(preview_id=ref)['error'] == 'launch_failed'
    with ready.rig.store() as store:
        receipt, = store.list('owner')
        assert receipt['status'] != 'running' and receipt['error']


def test_real_viewer_bridge_rejects_wrong_session_and_replay(ready):
    from gateway import session_server_requests as requests
    from gateway.plugin_command_choice import viewer_choices
    from hermes_cli.plugin_command_dispatch import invoke_plugin_command
    events = []

    class Stream:
        def __init__(self):
            self.fanout = self

        def transports(self):
            return [self]

        def publish(self, *args, **kwargs):
            pass

        def write(self, frame):
            events.append(frame)
            assert frame['method'] == 'clarify' and frame['params']['owner'] == 'viewer'
            assert frame['params']['questions'][0]['choices'] == ['Decline', 'Approve once']
            response = dict(id=frame['id'], result=dict(answers={'q0': 'Approve once'}, outcome='submitted'))
            def owns(session, stream):
                return session == 'owner' and stream is self
            assert not requests.resolve(response, session_ok=lambda *_: False)
            assert requests.resolve(response, session_ok=owns)
            assert not requests.resolve(response, session_ok=owns)

    ref = ready.stage()['preview_id']
    cmd = ready.tools.approval_command(lambda: ready.rig.service)
    with viewer_choices(SimpleNamespace(event_stream=Stream()), 'owner', 'viewer'):
        reply = invoke_plugin_command(cmd, ref, session_id='owner', session_key='key', platform='local')
    assert json.loads(reply)['ok'] and len(events) == 1
    handoff(ready, ready.call(preview_id=ref))


@pytest.mark.parametrize('cap', [2, 4])
def test_distinct_grants_share_profile_capacity(ready, cap):
    if cap != 4:
        ready.rig.raw['max_live_runs'] = cap
    with ready.rig.host.connection(board='check-board') as conn:
        cards = [ready.card] + [ready.rig.host.kanban.create_task(
            conn, title='Next', assignee='teammates') for _ in range(cap)]
    grants = [{'kanban_task': card, 'preview_id': approve(ready, kanban_task=card)} for card in cards]
    with ThreadPoolExecutor(cap) as pool:
        runs = list(pool.map(lambda grant: ready.call(**grant), grants[:-1]))
    assert all(run['ok'] for run in runs), runs
    busy = ready.call(**grants[-1])
    assert busy['error'] == 'too_many_live_runs' and str(cap) in busy['message']
    assert {row['run_id'] for row in busy['holders']} == {run['run_id'] for run in runs}
    assert len(ready.snapshot()['task_runs']) == cap
    handoff(ready, runs[0])
    other = approve(ready, kanban_task=cards[-1])
    assert ready.call(kanban_task=cards[-1], preview_id=other)['ok']


def test_card_busy_across_sessions_no_text_or_claims(ready):
    started = ready.call(preview_id=approve(ready))
    assert started['ok']
    busy = ready.stage(owner='another')
    assert busy['error'] == 'too_many_live_runs' and 'card' in busy['message']
    holder, = busy['holders']
    assert set(holder) == {'run_id', 'teammate', 'provider', 'kanban_board', 'kanban_task', 'elapsed_s'}
    assert holder['run_id'] == started['run_id'] and holder['elapsed_s'] >= 0
    assert holder['kanban_task'] == ready.card and holder['kanban_board'] == 'check-board'
    assert 'PRIVATE' not in str(busy) and ready.args['goal'] not in str(busy)
    assert len(ready.plans) == 1


def test_profile_limit_includes_other_sessions_and_routes(ready):
    with ready.rig.store() as store:
        for i, route in enumerate(['bifrost-local', 'bifrost-free', 'agy-acp', 'openai-codex']):
            store.insert({'run_id': f'tm_{i}', 'teammate': 'other', 'owner_session_id': 'other', 'pid': 1,
                              'goal': 'private', 'summary': 'secret', 'provider': route, 'status': 'running',
                              'instance_id': 'other', 'kanban_board': 'other-board', 'kanban_task': ready.card,
                              'created_at': ready.rig.service.clock() - 30})
            if i == 0:
                intent = {'board': 'check-board', 'card': ready.card}
                assert store.reserve_supervised('tm_probe', intent)
                store.release_supervised('tm_probe')
                assert not store.reserve_supervised('tm_probe', {'board': 'other-board', 'card': ready.card})
    result = ready.call(preview_id=approve(ready))
    assert len(result['holders']) == 4 and all(h['elapsed_s'] >= 30 for h in result['holders'])
    assert 'private' not in str(result) and 'secret' not in str(result) and not ready.plans
