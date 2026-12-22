"""Real ACP client, local JSON-RPC peer and disposable Kanban. Never runs agy."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from uuid import uuid4

import pytest


CAPTURES = Path(__file__).parent / 'fixtures' / 'acp_usage.json'


class Peer(asyncio.Transport):
    """Protocol fixture. Only the route and usage values come from sanitized captures."""
    rpc_error = None

    def __init__(self, capture):
        self.route = dict(capture['initial'])
        self.options = {k: sorted({v, capture['confirmed'][k]}) for k, v in self.route.items()}
        self.updates, self.final = capture['updates'], capture['final']
        self.session = 'offline-' + uuid4().hex
        self.requests = []
        self.closed = False
        self.reply = 'The supplied excerpt is consistent.'

    @asynccontextmanager
    async def streams(self):
        self.reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(self.reader)
        writer = asyncio.StreamWriter(self, protocol, self.reader, asyncio.get_running_loop())
        try:
            yield writer, self.reader
        finally:
            writer.close()

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True
        self.reader.feed_eof()

    def send(self, **frame):
        self.reader.feed_data((json.dumps(dict(jsonrpc='2.0', **frame)) + '\n').encode())

    def update(self, kind, **args):
        self.send(method='session/update', params=dict(sessionId=self.session,
                  update=dict(sessionUpdate=kind, **args)))

    def config(self):
        return [dict(id=k, name=k, type='select', currentValue=v,
                     options=[dict(name=o, value=o) for o in self.options[k]]) for k, v in self.route.items()]

    def write(self, data):
        frame = json.loads(data)
        self.requests.append(frame)
        method, params = frame.get('method'), frame.get('params', {})
        if method == 'initialize':
            result = dict(protocolVersion=1, agentCapabilities={})
        elif method == 'session/new':
            result = dict(sessionId=self.session, configOptions=self.config())
        elif method == 'session/fork':
            if self.rpc_error:
                self.send(id=frame['id'], error=self.rpc_error)
                return
            # Some fixtures reuse one wire peer for multiple worker processes.
            if self.calls('session/prompt'):
                self.session = 'offline-' + uuid4().hex
            result = dict(sessionId=self.session, configOptions=self.config())
        elif method == 'session/set_config_option':
            self.route[params['configId']] = params['value']
            result = dict(configOptions=self.config())
        elif method == 'session/prompt':
            for usage in self.updates:
                self.update('usage_update', used=999999, size=1048576,
                            _meta={'antigravity': {'turnUsage': usage}})
            self.update('agent_message_chunk', content=dict(type='text', text=self.reply))
            result = dict(stopReason='end_turn')
            if self.final is not None:
                result['usage'] = self.final
        else:
            return
        self.send(id=frame['id'], result=result)

    def calls(self, method):
        return [p['params'] for p in self.requests if p.get('method') == method]


@pytest.fixture
def lane(desk, tmp_path):
    from hermes_teammates.acp_lifecycle import AcpLifecycle
    workspace = tmp_path / 'empty'
    workspace.mkdir()
    desk.workspace = workspace
    desk.credits = ({'useG1Credits': False}, {'useG1Credits': False})
    def configure(capture):
        desk.peer = Peer(capture)
        route = capture['confirmed']
        desk.rig.raw['teammates']['worker'].update(route='agy-acp', model=route['model'],
                                                  reasoning_effort=route['thought_level'])
        desk.rig.host.acp = AcpLifecycle(desk.peer.streams, workspace, lambda: desk.credits)
    def launch():
        run = desk.call()
        assert not desk.prompts
        assert run['ok'], run
        return run['run_id']
    def wait(run_id):
        tool = desk.tools.handler('teammate_wait', lambda: desk.rig.service)
        reply = json.loads(tool(dict(run_ids=[run_id], wait_seconds=5), session_id='owner'))
        assert reply.get('done'), reply
        return reply['done'][0]
    desk.configure, desk.launch, desk.wait = configure, launch, wait
    configure(json.loads(CAPTURES.read_text())['denial'])
    yield desk
    assert not desk.rig.lifecycle.requests and not list(workspace.iterdir())


def test_one_read_only_turn_to_review(lane):
    run = lane.launch()
    result = lane.wait(run)
    assert result['status'] == 'succeeded' and result['kanban_outcome'] == 'review', result
    assert result['summary'] == lane.peer.reply
    assert result['provider'] == 'agy-acp' and result['model'] == lane.rig.raw['teammates']['worker']['model']
    assert lane.peer.calls('session/new') == [dict(cwd=str(lane.workspace), mcpServers=[])]
    setters = lane.peer.calls('session/set_config_option')
    assert [p['configId'] for p in setters[:2]] == ['model', 'thought_level']
    assert lane.peer.route == json.loads(CAPTURES.read_text())['denial']['initial']
    prompt, = lane.peer.calls('session/prompt')
    assert lane.args['goal'] in str(prompt) and 'PRIVATE' not in str(prompt)
    assert lane.peer.closed and len(lane.snapshot()['task_runs']) == 1


COLUMNS = ('tokens_input', 'tokens_output', 'tokens_cache_read', 'tokens_cache_write',
           'tokens_reasoning', 'tokens_total')


@pytest.mark.parametrize('which,expected', [
    ('denial', (6053, 474, 1108, 0, 348, 7635)),
    ('scope', (10881, 664, 5148, 0, 424, 16693)),
])
def test_captured_usage_committed_once(lane, which, expected):
    lane.configure(json.loads(CAPTURES.read_text())[which])
    run = lane.launch()
    with lane.rig.store() as store:
        initial = store.get(run, 'owner')
    # Even a colliding native hook is neither charged to this run nor consumed by it.
    lane.rig.service._child_sessions['unrelated'] = initial['subagent_id']
    lane.rig.service._token_usage['unrelated'] = {'tokens_input': 90001}
    lane.rig.raw['teammates']['worker']['route'] = 'openai-codex'
    result = lane.wait(run)
    assert result['kanban_outcome'] == 'review'
    with lane.rig.store() as store:
        row = store.get(run, 'owner')
    assert tuple(row[k] for k in COLUMNS) == expected
    assert tuple(result[k] for k in COLUMNS) == expected
    assert row['usage_source'] == 'final' and row['usage_issue'] is None
    assert result['api_calls'] is None and row['requested_effort'] == 'high'
    assert lane.rig.service._token_usage['unrelated']['tokens_input'] == 90001
    handle = lane.rig.host.handle_from_dict(json.loads(row['handle_json']))
    assert (handle.board, handle.task, handle.owner, handle.run_id) == ('check-board', lane.card, 'owner', run)
    assert handle.claim == json.loads(row['kanban_claim'])['kanban_run_id']
    before = lane.snapshot()
    again = lane.rig.service.finalize(run, lane.rig.host.acp.result(handle))
    assert again['finalized'] is False
    assert lane.wait(run) == result and before == lane.snapshot()
    with lane.rig.store() as store:
        assert store.list('owner') == [row]
    assert len(lane.peer.calls('session/prompt')) == 1


@pytest.mark.parametrize('case', ['fallback', 'duplicate', 'missing', 'zero', 'mismatch',
                                 'incomplete', 'bad_total', 'invalid_update', 'foreign', 'blank'])
def test_usage_evidence(lane, case):
    peer = lane.peer
    counts = (6053, 474, 1108, 0, 348, 7635)
    expected, source, issue = counts, 'final', None
    if case in ('duplicate', 'blank', 'fallback', 'invalid_update', 'foreign'):
        peer.final = None
        source = 'turnUsage'
    if case == 'duplicate' or case == 'blank':
        peer.updates.append(peer.updates[-1])
    if case == 'blank':
        peer.reply = '   '
    if case == 'missing':
        peer.final, peer.updates = None, []
        expected, source, issue = (None,) * 6, 'missing', 'missing'
    if case == 'zero':
        assert peer.final is not None
        peer.final = {k: 0 for k in peer.final}
        peer.updates = [peer.final]
        expected = (0,) * 6
    if case == 'mismatch':
        peer.updates.pop()
        issue = 'conflict'
    if case == 'incomplete':
        assert peer.final is not None
        del peer.final['thoughtTokens']
        expected, issue = (*counts[:4], None, counts[5]), 'incomplete'
    if case == 'bad_total':
        assert peer.final is not None
        peer.final['totalTokens'] = 100
        peer.updates = []
        expected, issue = (*counts[:5], 100), 'inconsistent_total'
    if case == 'invalid_update':
        peer.updates.append(dict(peer.updates[-1], inputTokens=True))
        issue = 'invalid_update'
    if case == 'foreign':
        update = peer.update
        def foreign(kind, **kwargs):
            update(kind, **kwargs)
            peer.send(method='session/update', params=dict(sessionId='foreign', update=dict(
                sessionUpdate='usage_update', used=0, size=1, _meta={'antigravity': {'turnUsage': peer.updates[0]}})))
        peer.update = foreign
    run = lane.launch()
    result = lane.wait(run)
    assert result['kanban_outcome'] == ('blocked' if case == 'blank' else 'review'), result
    assert result['status'] == ('failed' if case == 'blank' else 'succeeded')
    with lane.rig.store() as store:
        row, = store.list('owner')
    assert tuple(row[k] for k in COLUMNS) == expected
    assert (row['usage_source'], row['usage_issue']) == (source, issue)
    assert lane.wait(run) == result and len(peer.calls('session/prompt')) == 1


@pytest.mark.parametrize('case', ['unknown_model', 'unknown_effort', 'wrong_model', 'wrong_effort',
    'mode', 'duplicate', 'missing', 'empty_session', 'drift', 'unlisted_mode', 'unsupported_protocol'])
def test_route_mismatch_never_prompts(lane, case):
    peer = lane.peer
    original_config = peer.config
    original_send = peer.send
    def config():
        opts = original_config()
        sets = len(peer.calls('session/set_config_option'))
        for opt in opts:
            key = opt['id']
            if ((case == 'wrong_model' and key == 'model' and sets == 1) or
                (case == 'wrong_effort' and key == 'thought_level' and sets == 2) or
                (case == 'drift' and key == 'model' and sets == 2) or
                (case == 'mode' and key == 'mode' and sets == 2)):
                opt['currentValue'] = 'different'
            if case == 'unlisted_mode' and key == 'mode':
                opt['options'] = [dict(name='Other', value='other')]
        if case == 'duplicate':
            opts.append(opts[0])
        if case == 'missing':
            opts.pop()
        return opts
    def send(**frame):
        if case == 'unsupported_protocol' and 'protocolVersion' in frame.get('result', {}):
            frame['result']['protocolVersion'] = 99
        original_send(**frame)
    peer.config, peer.send = config, send
    if case == 'unknown_model':
        lane.rig.raw['teammates']['worker']['model'] = 'missing-model'
    if case == 'unknown_effort':
        lane.rig.raw['teammates']['worker']['reasoning_effort'] = 'low'
    if case == 'empty_session':
        peer.session = ''
    result = lane.wait(lane.launch())
    assert not peer.calls('session/prompt') and peer.closed
    assert result['status'] == 'failed' and result['kanban_outcome'] == 'blocked'
    assert result['tokens_total'] is None and result['api_calls'] is None


@pytest.mark.parametrize('which', [0, 1])
@pytest.mark.parametrize('value', [None, {}, {'useG1Credits': True}, {'useG1Credits': 0},
                                   {'useG1Credits': 'false'}])
def test_credit_guard_requires_explicit_false_in_both_sources(lane, which, value):
    lane.credits = list(lane.credits)
    lane.credits[which] = value
    result = lane.wait(lane.launch())
    assert not lane.peer.requests and result['kanban_outcome'] == 'blocked'


def test_credit_drift_before_prompt(lane):
    original = lane.peer.config
    def change():
        lane.credits[1]['useG1Credits'] = True
        return original()
    lane.peer.config = change
    result = lane.wait(lane.launch())
    assert not lane.peer.calls('session/prompt') and lane.peer.closed
    assert result['kanban_outcome'] == 'blocked'


@pytest.mark.parametrize('role', [dict(access='web_only'), dict(route='openai-codex'),
                                  dict(reasoning_effort=None)])
def test_no_implicit_capability_or_effort(lane, role):
    lane.rig.raw['teammates']['worker'].update(role)
    before = lane.snapshot()
    result = lane.stage()
    assert result.get('approval') == 'not_granted' and not lane.peer.requests
    assert 'preview_id' not in result and lane.snapshot() == before


def test_invalid_final_is_not_a_free_or_successful_turn(lane):
    lane.peer.final['inputTokens'] = True
    result = lane.wait(lane.launch())
    assert result['usage_issue'] == 'invalid_final' and result['tokens_input'] is None
    assert result['kanban_outcome'] == 'blocked'


def test_late_notifications_and_thoughts_never_enter_summary_or_totals(lane):
    peer = lane.peer
    raw = peer.send
    def late(**frame):
        if 'stopReason' in frame.get('result', {}):
            peer.update('agent_thought_chunk', content=dict(type='text', text='not for storage'))
            raw(**frame)
            peer.update('agent_message_chunk', content=dict(type='text', text='late'))
            peer.update('usage_update', size=21, used=1, _meta={'antigravity': {'turnUsage': peer.updates[0]}})
        else:
            raw(**frame)
    peer.send = late
    peer.final = None
    result = lane.wait(lane.launch())
    assert result['summary'] == peer.reply and result['tokens_total'] == 7635
    assert 'not for storage' not in str(lane.snapshot())


@pytest.mark.parametrize('manual', [True, False])
def test_pending_turn_stops_without_replay(lane, manual):
    import threading
    started = threading.Event()
    original = lane.peer.write
    def hang(data):
        message = json.loads(data)
        if message.get('method') == 'session/prompt':
            lane.peer.requests.append(message)
            started.set()
        else:
            original(data)
    lane.peer.write = hang
    lane.args['time_limit_seconds'] = 2 if manual else 1
    run = lane.launch()
    assert started.wait(3)
    with lane.rig.store() as store:
        row = store.get(run, 'owner')
    handle = lane.rig.host.handle_from_dict(json.loads(row['handle_json']))
    assert lane.rig.host.acp.wait(handle, timeout_seconds=0).timed_out
    if manual:
        stop = lane.tools.handler('teammate_stop', lambda: lane.rig.service)
        assert json.loads(stop(dict(run_id=run, reason='Stop fixture'), session_id='owner'))['ok']
    result = lane.wait(run)
    assert result['status'] == ('cancelled' if manual else 'failed')
    assert result['kanban_outcome'] == 'blocked' and lane.peer.closed
    assert len(lane.peer.calls('session/prompt')) == 1
    assert lane.peer.calls('session/cancel') == [dict(sessionId=lane.peer.session)]
    assert not lane.rig.lifecycle.cancels


def test_stop_during_restore_finishes_both_settings_before_close(lane):
    import threading

    capture = json.loads(CAPTURES.read_text())['scope']
    capture['initial']['thought_level'] = 'low'  # Exercise restoration of both settings.
    lane.configure(capture)
    peer = lane.peer
    pending = threading.Event()
    send = peer.send
    held = []

    def delay_ack(**frame):
        if 'configOptions' in frame.get('result', {}) and len(peer.calls('session/set_config_option')) == 3:
            held.append((asyncio.get_running_loop(), frame))
            pending.set()
        else:
            send(**frame)

    peer.send = delay_ack
    run = lane.launch()
    assert pending.wait(3)
    stop = lane.tools.handler('teammate_stop', lambda: lane.rig.service)
    assert json.loads(stop(dict(run_id=run, reason='Stop during restore'), session_id='owner'))['ok']
    loop, ack = held[0]
    if not peer.closed:
        loop.call_soon_threadsafe(lambda: None if peer.closed else send(**ack))
    result = lane.wait(run)
    assert result['status'] == 'cancelled' and result['kanban_outcome'] == 'blocked'
    assert peer.route == capture['initial'] and peer.closed
    assert len(peer.calls('session/prompt')) == 1
    assert [s['configId'] for s in peer.calls('session/set_config_option')] == [
        'model', 'thought_level', 'model', 'thought_level']


def test_background_monitor_hands_off_exactly_once(lane):
    service = lane.rig.service
    del service.start_monitor  # Exercise the real monitor instead of the usual test stub.
    run = lane.launch()
    monitor = service.monitors.get(run)
    if monitor:
        monitor.join(timeout=5)
        assert not monitor.is_alive()
    with lane.rig.store() as store:
        row = store.get(run, 'owner')
    assert row['kanban_outcome'] == 'review' and row['tokens_total'] == 7635
    before = lane.snapshot()
    assert lane.wait(run)['kanban_outcome'] == 'review'
    assert before == lane.snapshot() and len(lane.peer.calls('session/prompt')) == 1


def test_mutated_result_identity_cannot_complete_or_charge_another_claim(lane):
    from dataclasses import replace
    from types import SimpleNamespace
    run = lane.launch()
    with lane.rig.store() as store:
        row = store.get(run, 'owner')
    handle = lane.rig.host.handle_from_dict(json.loads(row['handle_json']))
    assert not lane.rig.host.acp.wait(handle, timeout_seconds=4).timed_out
    result = lane.rig.host.acp.result(handle)
    before = lane.snapshot()
    for change in (dict(claim=0), dict(run_id='other'), dict(board='elsewhere'), dict(owner='other')):
        wrong = replace(handle, **change)
        assert lane.rig.host.acp.status(wrong).state == 'UNKNOWN'
        fake = SimpleNamespace(**{**vars(result), 'handle': wrong})
        assert lane.rig.service.finalize(run, fake)['error'] == 'handle_mismatch'
    with lane.rig.store() as store:
        assert store.get(run, 'owner') == row
    assert before == lane.snapshot()
    assert lane.wait(run)['kanban_outcome'] == 'review'


def test_incoherent_config_readback_restores_original_selection(lane):
    original = lane.peer.config
    initial = dict(lane.peer.route)
    def wrong():
        options = original()
        if len(lane.peer.calls('session/set_config_option')) == 1:
            options[0]['currentValue'] = initial['model']
        return options
    lane.peer.config = wrong
    assert lane.wait(lane.launch())['kanban_outcome'] == 'blocked'
    assert lane.peer.route == initial and not lane.peer.calls('session/prompt')


@pytest.mark.parametrize('case', ['echo', 'model', 'thought_level', 'mode', 'missing', 'duplicate',
                                  'choices', 'revert', 'tool_call', 'current_mode_update'])
def test_post_selection_notification(lane, case):
    # AGY 1.6.1 replies to set_config_option first and can notify after prompt starts.
    # Live text/usage, reconstructed notification timing and reduced option catalog.
    capture = json.loads(CAPTURES.with_name('acp_text.json').read_text())
    lane.configure(capture)
    peer = lane.peer
    peer.reply = capture['answer']
    lane.args.update({key: capture['brief'][key] for key in ('goal', 'acceptance_check')})
    lane.rig.raw['teammates']['worker']['instructions'] = capture['brief']['instructions']
    write = peer.write

    def notify(data):
        if json.loads(data).get('method') == 'session/prompt':
            options = peer.config()
            if case in ('model', 'thought_level', 'mode', 'revert'):
                key = 'model' if case == 'revert' else case
                entry = next(o for o in options if o['id'] == key)
                entry['currentValue'] = capture['initial']['model'] if key == 'model' else 'changed'
            elif case == 'missing':
                options.pop()
            elif case == 'duplicate':
                options.append(options[0])
            elif case == 'choices':
                options[0]['options'].append(dict(name='extra', value='extra'))
            elif case == 'tool_call':
                peer.update('tool_call', toolCallId='unexpected', title='not permitted')
            elif case == 'current_mode_update':
                peer.update('current_mode_update', currentModeId='auto')
            peer.update('config_option_update', configOptions=options)
            if case == 'revert':
                peer.update('config_option_update', configOptions=peer.config())
        write(data)

    peer.write = notify
    run = lane.launch()
    result = lane.wait(run)
    with lane.rig.store() as store:
        row = store.get(run, 'owner')
    assert len(peer.calls('session/prompt')) == len(lane.snapshot()['task_runs']) == 1
    assert peer.route == capture['initial']
    assert row['usage_source'] == 'final' and not row['usage_issue']
    assert row['tokens_total'] == capture['final']['totalTokens']
    if case == 'echo':
        assert result['kanban_outcome'] == 'review' and result['status'] == 'succeeded'
        assert result['summary'] == capture['answer']
    else:
        assert result['kanban_outcome'] == 'blocked' and result['status'] == 'failed'
        assert not row['summary']