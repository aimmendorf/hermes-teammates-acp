"""Read batches: independent wire identities; exact plans keep exclusive writes."""
import copy
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_acp_freeform import coding as coding
from test_acp_lane import CAPTURES, Peer
from test_acp_scope import dispatch, install


def read(stage, key, name, done=False, **bounds):
    raw = dict(Path=str(stage / name), **bounds)
    return dict(sessionUpdate='tool_call_update' if done else 'tool_call',
                status='completed' if done else 'in_progress', toolCallId=key,
                kind='read', title='Read', name='read_file', locations=[{'path': raw['Path']}],
                rawInput=raw, args=raw.copy())


@pytest.fixture
def guard(tmp_path):
    from hermes_teammates.acp_scope import EditGuard
    workspace = SimpleNamespace(path=tmp_path, plan={'access': 'scoped_write',
        'source_snapshot': {'a': {}, 'b': {}}, 'writable_paths': ['a']},
        expected={'a': b'old', 'b': b'other'}, verify=lambda: None)
    return EditGuard(workspace, None)


@pytest.mark.parametrize('bounds', [{'StartLine': 300}, {'EndLine': 3},
                                    {'StartLine': 1, 'EndLine': 1}, {'StartLine': 3, 'EndLine': 301}])
def test_slice(guard, tmp_path, bounds):
    for done in (False, True):
        guard.update(read(tmp_path, '1', 'a', done, **bounds))
    assert guard.phase == 'idle' and guard.reads == {'a'}


@pytest.mark.parametrize('bounds', [{'StartLine': 0}, {'EndLine': -1}, {'StartLine': 1.0},
    {'EndLine': True}, {'StartLine': '1'}, {'EndLine': None}, {'StartLine': 3, 'EndLine': 2},
    {'Target': 'old'}, {'Offset': 5}, {'ByteOffset': -1}, {'StartLine': 0, 'EndLine': False},
    {'StartLine': None, 'ByteOffset': []}])
def test_untrusted_bounds(guard, tmp_path, bounds):
    event = read(tmp_path, 'r', 'a', **bounds)
    if 'Target' in bounds or 'Offset' in bounds:
        with pytest.raises(ValueError, match='^guard:read_extra_keys$'):
            guard.update(event)
    elif any(value is not None and type(value) is not int for value in bounds.values()):
        with pytest.raises(ValueError, match='^guard:read_bounds$'):
            guard.update(event)
    else:
        guard.update(event)
        assert guard.calls['r'].expect_failed
        with pytest.raises(ValueError, match='^guard:read_bounds$'):
            guard.update(dict(event, sessionUpdate='tool_call_update', status='completed'))
    assert not guard.reads and not guard.failures


BAD_RANGES = [
    ({'StartLine': 0}, 'StartLine', 'lt_min', True, False),
    ({'EndLine': -1}, 'EndLine', 'lt_min', False, True),
    ({'ByteOffset': -1}, 'ByteOffset', 'lt_min', False, True),
    ({'StartLine': None}, 'StartLine', 'null', None, None),
    ({'EndLine': None}, 'EndLine', 'null', None, None),
    ({'ByteOffset': None}, 'ByteOffset', 'null', None, None),
    ({'StartLine': 3, 'EndLine': 2}, 'range', 'reversed', False, False),
]


@pytest.mark.parametrize('bad', BAD_RANGES)
@pytest.mark.parametrize('start', ['failed', 'pending', 'in_progress'])
def test_rejected_range_can_retry(guard, tmp_path, caplog, bad, start):
    bounds, field, reason, zero, negative = bad
    event = dict(read(tmp_path, 'miss', 'a', **bounds), status=start)
    guard.update(event)
    if start != 'failed':
        assert guard.calls['miss'].expect_failed and not guard.failures
        guard.update(dict(event, sessionUpdate='tool_call_update', status='failed'))
    assert not guard.reads and not guard.calls and guard.failures == 1
    assert bounds_log(caplog) == [dict(event='guard_read_bounds', field=field,
        value_type='NoneType' if reason == 'null' else 'int', violation=reason,
        status=start, single_frame=start == 'failed', retryable=True,
        is_zero=zero, is_negative=negative, failures=0)]
    with pytest.raises(ValueError, match='^guard:call_id$'):
        guard.update(event)
    for done in (False, True):
        guard.update(read(tmp_path, 'ok', 'a', done, StartLine=1, EndLine=1, ByteOffset=0))
    assert guard.reads == {'a'} and not guard.calls and guard.failures == 0


@pytest.mark.parametrize('bad', BAD_RANGES)
@pytest.mark.parametrize('action', ['completed', 'request', 'decide', 'unfinished', 'plan'])
def test_bad_range_never_authorizes_read(guard, tmp_path, caplog, bad, action):
    from acp.schema import ToolCallUpdate

    event = read(tmp_path, 'r', 'a', **bad[0])
    if action == 'plan':
        guard.steps = [{'path': 'a'}]
    elif action == 'completed':
        event['status'] = 'completed'
    else:
        guard.update(event)
        if action != 'unfinished':
            guard.update(dict(event, sessionUpdate='tool_call_update', status='pending'))
    code = 'unfinished_call' if action == 'unfinished' else 'read_bounds'
    with pytest.raises(ValueError, match=f'^guard:{code}$'):
        if action == 'request':
            guard.request(dict(sessionId='s', toolCall=dict(event, status='pending')))
        elif action == 'decide':
            guard.decide('s', ToolCallUpdate.model_validate(dict(event, status='pending')), [])
        elif action == 'unfinished':
            guard.result({})
        else:
            guard.update(event)
    assert not guard.reads and not guard.failures
    if action != 'unfinished':
        last = bounds_log(caplog)[-1]
        assert last['retryable'] is False and last['single_frame'] is (action == 'completed')
        assert last['status'] == ('pending' if action in ('request', 'decide') else event['status'])


def test_bad_range_failure_budget(guard, tmp_path, caplog):
    for i in range(5):
        event = read(tmp_path, str(i), 'a', EndLine=None)
        guard.update(event)
        guard.update(dict(event, sessionUpdate='tool_call_update', status='failed'))
    assert guard.failures == 5 and not guard.reads
    with pytest.raises(ValueError, match='^guard:failure_limit$'):
        guard.update(dict(read(tmp_path, 'sixth', 'a', StartLine=0), status='failed'))
    assert [item['failures'] for item in bounds_log(caplog)] == list(range(6))


@pytest.mark.parametrize('fault,code', [('scope', 'read_out_of_scope'), ('absent', 'read_out_of_scope'),
    ('unknown', 'read_extra_keys'), ('echo', 'read_bounds'), ('changed', 'input_mismatch'),
    ('output', 'invalid_action'), ('disk', 'disk_mismatch')])
def test_bad_range_still_validates_failure(guard, tmp_path, caplog, fault, code):
    event = read(tmp_path, 'r', 'outside' if fault == 'scope' else 'a', StartLine=0)
    status = 'failed'
    if fault == 'absent':
        del guard.workspace.expected['a']
    if fault in ('scope', 'absent'):
        status = 'completed'  # A failed out-of-scope read is a bounded retry; success is fatal.
    if fault not in ('scope', 'absent'):
        guard.update(event)
        event['sessionUpdate'] = 'tool_call_update'
    if fault == 'unknown':
        event['args']['private-key'] = 'private-value'
    elif fault == 'echo':
        event['args']['StartLine'] = False
    elif fault == 'changed':
        event['args']['StartLine'] = event['rawInput']['StartLine'] = 1
    elif fault == 'output':
        event['content'] = [{'type': 'terminal', 'terminalId': 'private-value'}]
    elif fault == 'disk':
        def dirty():
            raise OSError('private-value')
        guard.workspace.verify = dirty
    with pytest.raises(ValueError, match=f'^guard:{code}$'):
        guard.update(dict(event, status=status))
    assert not guard.reads and guard.failures == 0
    assert 'private-' not in caplog.text and tmp_path.name not in caplog.text


def bounds_log(caplog):
    records = [r for r in caplog.records if r.name == 'hermes_teammates.acp_scope']
    assert records and all(r.levelname == 'WARNING' and not r.exc_info and not r.args for r in records)
    warnings = [json.loads(r.getMessage()) for r in records]
    for item in warnings:
        assert set(item) == {'event', 'field', 'value_type', 'violation', 'status', 'single_frame',
                             'retryable', 'is_zero', 'is_negative', 'failures'}
        assert item['event'] == 'guard_read_bounds'
        assert item['field'] in ('StartLine', 'EndLine', 'ByteOffset', 'range')
        assert item['value_type'] in ('int', 'bool', 'float', 'str', 'NoneType', 'other')
        assert item['violation'] in ('lt_min', 'reversed', 'null', 'non_int', 'args_mismatch')
        assert item['status'] in ('pending', 'in_progress', 'completed', 'failed', 'other')
        assert type(item['failures']) is int
        assert type(item['single_frame']) is bool and type(item['retryable']) is bool
        for key in ('is_zero', 'is_negative'):
            assert type(item[key]) is (bool if item['value_type'] == 'int' else type(None))
    return warnings


@pytest.mark.parametrize('value,tag', [(True, 'bool'), (1.0, 'float'), ('peer-secret', 'str'),
                                      (['peer-secret'], 'other'), ({'peer-key': 'peer-secret'}, 'other')])
def test_bounds_diagnostics(guard, tmp_path, caplog, value, tag):
    event = read(tmp_path, 'private-call', 'a', StartLine=value)
    event.update(status='failed', rawOutput='peer-secret', title='private-title')
    with pytest.raises(ValueError, match='^guard:read_bounds$'):
        guard.update(event)
    assert bounds_log(caplog) == [dict(event='guard_read_bounds', field='StartLine', value_type=tag,
        violation='non_int', status='failed', single_frame=True, retryable=False,
        is_zero=None, is_negative=None, failures=0)]
    assert all(secret not in caplog.text for secret in (tmp_path.name, 'peer-secret', 'peer-key',
                                                       'private-call', 'private-title'))
    assert not guard.reads and not guard.calls and not guard.failures


@pytest.mark.parametrize('raw,echo', [(1, True), (1, 1.0), (0, False), (0, 1), (None, 0)])
def test_contradictory_read_args(guard, tmp_path, caplog, raw, echo):
    event = read(tmp_path, 'r', 'a', StartLine=raw)
    event['args']['StartLine'] = echo
    with pytest.raises(ValueError, match='^guard:read_bounds$'):
        guard.update(event)
    warning, = bounds_log(caplog)
    assert warning['violation'] == 'args_mismatch' and warning['retryable'] is False
    assert warning['field'] == 'StartLine' and warning['value_type'] == type(echo).__name__
    assert not guard.calls and not guard.failures


@pytest.mark.parametrize('single', [True, False])
@pytest.mark.parametrize('status', ['failed', 'completed'])
def test_bad_bounds_dispatch(desk, tmp_path, project_repo, caplog, single, status):
    class Reader(Peer):
        def write(self, data):
            if json.loads(data).get('method') == 'session/prompt':
                bad = read(self.stage, 'bad', 'private-file', StartLine=0)
                end = dict(bad, status=status, rawOutput='private-output')
                if not single:
                    self.send(method='session/update', params=dict(sessionId=self.session, update=bad))
                    end['sessionUpdate'] = 'tool_call_update'
                self.send(method='session/update', params=dict(sessionId=self.session, update=end))
                retry = dict(read(self.stage, 'retry', 'private-file', StartLine=1), status='completed')
                self.send(method='session/update', params=dict(sessionId=self.session, update=retry))
            super().write(data)

    peer = Reader(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'read_only', peer)
    root = tmp_path / 'repo'
    root.mkdir()
    (root / 'private-file').write_bytes(b'private-content')
    desk.args.update(goal='private-goal', source_root=project_repo(root), read_paths=['private-file'])
    result = dispatch(desk)
    with desk.rig.store() as store:
        error = store.get(result['run_id'], 'owner')['error']
    if status == 'failed':
        assert result['kanban_outcome'] == 'review', error
    else:
        assert result['kanban_outcome'] == 'blocked'
        assert error == 'Unverified ACP turn: guard:read_bounds'
    warnings = bounds_log(caplog)
    assert warnings[-1]['retryable'] is (status == 'failed')
    assert not any(s in json.dumps(warnings) for s in ('private-', tmp_path.name))
    assert (root / 'private-file').read_bytes() == b'private-content'


@pytest.mark.parametrize('status', ['completed', 'unknown-peer-status'])
def test_waiting_read_cannot_change_outcome(guard, tmp_path, caplog, status):
    event = dict(read(tmp_path, 'r', 'a', StartLine=0), status='pending')
    guard.update(event)
    guard.update(dict(event, sessionUpdate='tool_call_update', status='in_progress'))
    if status == 'completed':
        # A valid echo cannot retroactively make the original range safe.
        event = read(tmp_path, 'r', 'a', StartLine=1)
    with pytest.raises(ValueError, match='^guard:read_bounds$'):
        guard.update(dict(event, sessionUpdate='tool_call_update', status=status))
    warning = bounds_log(caplog)[-1]
    assert warning['status'] == ('completed' if status == 'completed' else 'other')
    assert not warning['retryable'] and 'unknown-peer-status' not in caplog.text
    assert not guard.reads and not guard.failures


def test_bad_range_needs_matching_args(guard, tmp_path):
    event = dict(read(tmp_path, 'r', 'a', StartLine=0), status='failed')
    del event['args']
    with pytest.raises(ValueError, match='^guard:read_bounds$'):
        guard.update(event)
    assert not guard.reads and not guard.failures


@pytest.mark.parametrize('status', ['failed', 'completed'])
def test_writer_bad_range_before_edit(coding, status):
    def inject(event, tool):
        if event != 'tool_call:in_progress' or tool['kind'] != 'edit':
            return
        peer = coding.peer
        bad = read(peer.stage, 'r', 'contract.txt', EndLine=None)
        retry = read(peer.stage, 'ok', 'contract.txt', StartLine=1)
        for frame in (bad, dict(bad, status=status, sessionUpdate='tool_call_update'),
                      dict(retry, status='completed')):
            peer.send(method='session/update', params=dict(sessionId=peer.session, update=frame))

    coding.peer.mutate = inject
    result = dispatch(coding)
    if status == 'failed':
        assert result['kanban_outcome'] == 'review' and coding.peer.decisions == ['allow_once']
        assert '+return_value = 17' in result['summary']
    else:
        assert result['kanban_outcome'] == 'blocked' and 'allow_once' not in coding.peer.decisions
        with coding.rig.store() as store:
            assert store.get(result['run_id'], 'owner')['error'] == 'Unverified ACP turn: guard:read_bounds'


def test_out_of_order(guard, tmp_path):
    guard.update(read(tmp_path, '1', 'a'))
    guard.update(read(tmp_path, '2', 'b'))
    guard.update(read(tmp_path, '2', 'b', True))
    assert guard.phase != 'idle' and guard.reads == {'b'}
    guard.update(read(tmp_path, '1', 'a', True))
    assert guard.phase == 'idle' and guard.reads == {'a', 'b'}


@pytest.mark.parametrize('fault', ['moved', 'dropped', 'changed', 'args', 'wrong_id', 'reused', 'unknown_path'])
def test_read_identity(guard, tmp_path, fault):
    guard.update(read(tmp_path, '1', 'a', StartLine=1))
    guard.update(read(tmp_path, '2', 'b', StartLine=1))
    event = read(tmp_path, '1', 'a', True, StartLine=1)
    if fault == 'moved':
        event = read(tmp_path, '1', 'b', True, StartLine=1)
    elif fault == 'dropped':
        event = read(tmp_path, '1', 'a', True)
    elif fault == 'changed':
        event = read(tmp_path, '1', 'a', True, StartLine=2)
    elif fault == 'args':
        event['args']['StartLine'] = True
    elif fault == 'wrong_id':
        event['toolCallId'] = '3'
    elif fault == 'reused':
        guard.update(event)
        event = read(tmp_path, '1', 'a')
    else:
        event = dict(read(tmp_path, '3', 'private'), status='completed')
    with pytest.raises(ValueError):
        guard.update(event)


@pytest.mark.parametrize('first', ['read', 'edit', 'edit-twice'])
def test_edits_are_exclusive(guard, tmp_path, first):
    # Only the explicit fixture protocol requires exclusive, ordered edits.
    guard.steps = [dict(path='a', target='old', replacement='new', expect='edit')]
    path = str(tmp_path / 'a')
    edit = dict(read(tmp_path, 'w', 'a'), name='edit_file', kind='edit',
                rawInput=dict(Path=path, Target='old', Replacement='new'))
    del edit['args']
    other = read(tmp_path, 'r', 'b') if first != 'edit-twice' else dict(edit, toolCallId='w2')
    guard.update(other if first == 'read' else edit)
    with pytest.raises(ValueError):
        guard.update(edit if first == 'read' else other)


@pytest.mark.parametrize('unfinished', [False, True])
def test_batch_through_assignment(desk, tmp_path, project_repo, unfinished):
    class Batch(Peer):
        stage: Path

        def write(self, data):
            if json.loads(data).get('method') == 'session/prompt':
                for i in [1, 2, 3, 4, -3, -2, -4] + ([] if unfinished else [-1]):
                    event = read(self.stage, str(abs(i)), 'a.txt' if i % 2 else 'b.txt',
                                 i < 0, StartLine=abs(i), EndLine=310)
                    self.send(method='session/update', params=dict(sessionId=self.session, update=event))
            super().write(data)

    peer = Batch(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'read_only', peer)
    root = tmp_path / 'repo'
    root.mkdir()
    for name in ['a.txt', 'b.txt']:
        (root / name).write_bytes(b'text\n' * 350)
    desk.args.update(source_root=project_repo(root), read_paths=['a.txt', 'b.txt'])
    result = dispatch(desk)
    if unfinished:
        assert result['status'] == 'failed' and result.get('kanban_outcome') != 'review'
    else:
        assert result['kanban_outcome'] == 'review'


# Freeform reads outside the staged inputs: tracked to a failure, never granted.
OPTIONS = [dict(kind='reject_once', optionId='deny-id', name='Deny'),
           dict(kind='allow_once', optionId='allow-id', name='Allow')]
TEXT = [{'type': 'content', 'content': {'type': 'text', 'text': 'private-text'}}]


def prepare(guard):
    guard.workspace.plan['source_snapshot']['new'] = {'absent': True}
    guard.cancel = threading.Event()
    checks = []
    guard.workspace.verify = lambda *args, **kwargs: checks.append((args, kwargs))
    return checks


def outside(tmp_path, key, category, status='pending'):
    path = {'relative': 'a', 'outside_workspace': str(tmp_path.parent / 'private-elsewhere' / 'a'),
            'unstaged_in_workspace': str(tmp_path / 'private-unstaged'),
            'absent_new_file': str(tmp_path / 'new')}[category]
    raw = {'Path': path}
    return dict(sessionUpdate='tool_call', status=status, toolCallId=key, kind='read', title='Read',
                name='read_file', locations=[{'path': path}], rawInput=raw, args=raw.copy())


def advance(event, status, **extra):
    return dict(event, sessionUpdate='tool_call_update', status=status, **extra)


def permit(guard, event, choices=None, session='s', options=OPTIONS):
    from acp.schema import ToolCallUpdate

    tool = {k: v for k, v in event.items() if k != 'sessionUpdate'}
    tool['status'] = 'pending'
    guard.request(dict(sessionId='s', options=options, toolCall=tool))
    picked = [SimpleNamespace(kind=o['kind'], option_id=o['optionId']) for o in (choices or options)]
    return guard.decide(session, ToolCallUpdate.model_validate(tool), picked)


def scope_log(caplog):
    found = [json.loads(r.getMessage()) for r in caplog.records if r.name == 'hermes_teammates.acp_scope']
    return [item for item in found if item['event'] == 'guard_out_of_scope']


def entry(category, status, single, retryable, kind='read'):
    return {'event': 'guard_out_of_scope', 'kind': kind, 'category': category, 'status': status,
            'single_frame': single, 'staged_count': 3, 'has_read_paths': False, 'retryable': retryable}


def sanitized(caplog, tmp_path):
    assert all(s not in caplog.text for s in ('private-', tmp_path.name))


def test_denied_out_of_scope_read_then_staged_edit(guard, tmp_path, caplog):
    checks = prepare(guard)
    event = outside(tmp_path, 'oos', 'unstaged_in_workspace')
    guard.update(event)
    call = guard.calls['oos']
    assert call.out_of_scope == 'unstaged_in_workspace' and call.expect_failed and call.name is None
    assert permit(guard, event) == 'deny-id'
    assert call.phase == 'denied' and not call.granted and call.pending is None
    with pytest.raises(ValueError, match='^guard:permission_order$'):
        permit(guard, event)
    guard.update(advance(event, 'in_progress'))
    assert call.phase == 'denied' and not call.granted
    with pytest.raises(ValueError, match='^guard:pending_order$'):
        guard.update(advance(event, 'pending'))
    settled = len(checks)
    guard.update(advance(event, 'failed', rawOutput='private-output', content=TEXT))
    assert checks[settled:] == [((), {})]  # The settled workspace was verified unchanged.
    assert not guard.calls and not guard.reads and guard.failures == 1 and guard.scope_misses == 1
    assert not list(tmp_path.iterdir())
    # A valid staged edit still needs, and receives, its own grant.
    path = str(tmp_path / 'a')
    raw = dict(Path=path, Target='old', Replacement='new')
    edit = dict(sessionUpdate='tool_call', toolCallId='w', kind='edit', name='edit_file', title='Edit',
                status='pending', locations=[{'path': path}], rawInput=raw, args=dict(raw))
    diff = [dict(type='diff', path=path, oldText='old', newText='new')]
    guard.update(edit)
    assert permit(guard, dict(edit, content=diff)) == 'allow-id'
    guard.workspace.staged_bytes = lambda name: (b'new', None)
    guard.update(advance(edit, 'in_progress'))
    guard.update(advance(edit, 'completed', content=diff, rawOutput={}))
    assert guard.completed == [{'path': 'a', 'expect': 'edit'}] and guard.workspace.expected['a'] == b'new'
    assert guard.failures == 0 and guard.scope_misses == 1 and not guard.calls
    assert scope_log(caplog) == [entry('unstaged_in_workspace', 'pending', False, True)]
    sanitized(caplog, tmp_path)


@pytest.mark.parametrize('category', ['relative', 'outside_workspace', 'unstaged_in_workspace',
                                      'absent_new_file'])
def test_single_failed_out_of_scope(guard, tmp_path, caplog, category):
    checks = prepare(guard)
    event = dict(outside(tmp_path, 'x', category, 'failed'), rawOutput='private-output', content=TEXT)
    guard.update(event)
    assert guard.seen == {'x'} and not guard.calls and not guard.reads
    assert guard.failures == 1 and guard.scope_misses == 1 and checks == [((), {})]
    assert not list(tmp_path.iterdir())
    assert scope_log(caplog) == [entry(category, 'failed', True, True)]
    sanitized(caplog, tmp_path)
    with pytest.raises(ValueError, match='^guard:call_id$'):
        guard.update(event)


@pytest.mark.parametrize('start,steps', [('pending', ['in_progress']), ('in_progress', ['in_progress']),
                                         ('pending', ['pending', 'in_progress']), ('in_progress', [])])
def test_out_of_scope_progress(guard, tmp_path, caplog, start, steps):
    prepare(guard)
    event = outside(tmp_path, 'x', 'absent_new_file', start)
    guard.update(event)
    for status in steps:
        guard.update(advance(event, status))
        assert not guard.calls['x'].granted
    guard.update(advance(event, 'failed'))
    assert not guard.calls and not guard.reads and guard.failures == 1
    assert scope_log(caplog) == [entry('absent_new_file', start, False, True)]


@pytest.mark.parametrize('route', ['single', 'update', 'progress', 'denied', 'denied-progress'])
def test_out_of_scope_completion_is_fatal(guard, tmp_path, caplog, route):
    prepare(guard)
    event = outside(tmp_path, 'x', 'outside_workspace')
    if route == 'single':
        final = dict(event, status='completed', content=TEXT)
    else:
        guard.update(event)
        if route.startswith('denied'):
            assert permit(guard, event) == 'deny-id'
        if route.endswith('progress'):
            guard.update(advance(event, 'in_progress'))
        final = advance(event, 'completed', content=TEXT)
    with pytest.raises(ValueError, match='^guard:read_out_of_scope$'):
        guard.update(final)
    assert not guard.reads and not guard.failures
    last = scope_log(caplog)[-1]
    assert last == entry('outside_workspace', 'completed', route == 'single', False)
    sanitized(caplog, tmp_path)


@pytest.mark.parametrize('alternate', [False, True])
def test_out_of_scope_budget(guard, tmp_path, caplog, alternate):
    prepare(guard)
    for i in range(5):
        guard.update(outside(tmp_path, f'x{i}', 'relative', 'failed'))
        if alternate:
            guard.update(dict(read(tmp_path, f'ok{i}', 'a'), status='completed'))
    assert guard.scope_misses == 5 and guard.failures == (0 if alternate else 5)
    for status in ('failed', 'pending'):
        with pytest.raises(ValueError, match='^guard:failure_limit$'):
            guard.update(outside(tmp_path, 'x-' + status, 'relative', status))
    assert not guard.calls and guard.reads == ({'a'} if alternate else set())
    assert [item['retryable'] for item in scope_log(caplog)] == [True] * 5 + [False] * 2


@pytest.mark.parametrize('fault,code', [('disk', 'disk_mismatch'), ('location', 'location_shape'),
    ('echo', 'read_bounds'), ('extra', 'read_extra_keys'), ('bounds', 'read_bounds'),
    ('output', 'invalid_action'), ('tool', 'unexpected_tool'), ('shape', 'tool_shape')])
@pytest.mark.parametrize('single', [True, False])
def test_out_of_scope_still_validates(guard, tmp_path, caplog, fault, code, single):
    prepare(guard)
    event = outside(tmp_path, 'x', 'outside_workspace', 'failed' if single else 'in_progress')
    if not single:
        guard.update(event)
        event = advance(event, 'failed')
    event = copy.deepcopy(event)
    if fault == 'disk':
        def dirty(*args, **kwargs):
            raise OSError('private-value')
        guard.workspace.verify = dirty
    elif fault == 'location':
        event['locations'] = [{'path': str(tmp_path / 'a')}]
    elif fault == 'echo':
        event['args']['Path'] = str(tmp_path / 'a')
    elif fault == 'extra':
        event['args']['private-key'] = 'private-value'
    elif fault == 'bounds':
        event['rawInput']['StartLine'] = event['args']['StartLine'] = True
    elif fault == 'output':
        event['content'] = [{'type': 'terminal', 'terminalId': 'private-value'}]
    elif fault == 'tool':
        event['name'] = 'edit_file'
    else:
        event['private-key'] = 'private-value'
    with pytest.raises(ValueError, match=f'^guard:{code}$'):
        guard.update(event)
    assert not guard.reads and guard.failures == 0
    sanitized(caplog, tmp_path)


@pytest.mark.parametrize('fault,code', [('session', 'permission_order'), ('choices', 'invalid_action'),
                                        ('duplicate', 'invalid_action'), ('cancel', 'cancelled')])
def test_denied_read_keeps_permission_checks(guard, tmp_path, fault, code):
    prepare(guard)
    event = outside(tmp_path, 'x', 'unstaged_in_workspace')
    guard.update(event)
    options, choices, session = OPTIONS, None, 's'
    if fault == 'session':
        session = 'other'
    elif fault == 'choices':
        choices = OPTIONS[::-1]
    elif fault == 'duplicate':
        options = [dict(o, optionId='same') for o in OPTIONS]
    else:
        guard.cancel.set()
    with pytest.raises(ValueError, match=f'^guard:{code}$'):
        permit(guard, event, choices, session, options)
    assert guard.calls['x'].phase == 'pending' and not guard.calls['x'].granted and not guard.reads


@pytest.mark.parametrize('status', ['pending', 'in_progress', 'failed', 'completed'])
def test_fixed_plan_out_of_scope_read_is_fatal(guard, tmp_path, caplog, status):
    prepare(guard)
    guard.steps = [dict(path='a', target='old', replacement='new', expect='edit')]
    with pytest.raises(ValueError, match='^guard:read_out_of_scope$'):
        guard.update(outside(tmp_path, 'x', 'unstaged_in_workspace', status))
    assert not guard.calls and not guard.seen and not guard.scope_misses and not guard.failures
    assert scope_log(caplog) == [entry('unstaged_in_workspace', status, status in ('failed', 'completed'),
                                       False)]


@pytest.mark.parametrize('target,category', [('private-other', 'unstaged_in_workspace'), ('b', 'read_only_edit')])
@pytest.mark.parametrize('status', ['pending', 'in_progress'])
def test_freeform_out_of_scope_edit_is_immediate(guard, tmp_path, caplog, target, category, status):
    prepare(guard)
    path = str(tmp_path / target)
    edit = dict(sessionUpdate='tool_call', toolCallId='w', kind='edit', name='edit_file', title='Edit',
                status=status, locations=[{'path': path}],
                rawInput=dict(Path=path, Target='other', Replacement='x'))
    with pytest.raises(ValueError, match='^guard:edit_out_of_scope$'):
        guard.update(edit)
    assert not guard.calls and not guard.seen and not guard.scope_misses
    assert scope_log(caplog) == [entry(category, status, False, False, kind='edit')]


def bounded(event, **bounds):
    event = copy.deepcopy(event)
    event['rawInput'].update(bounds)
    event['args'].update(bounds)
    return event


@pytest.mark.parametrize('prior', [4, 5])
@pytest.mark.parametrize('bounds', [{}, {'StartLine': 0}])
def test_failure_budget_spans_out_of_scope(guard, tmp_path, caplog, prior, bounds):
    checks = prepare(guard)
    for i in range(prior):
        event = read(tmp_path, f'f{i}', 'a')
        guard.update(event)
        guard.update(advance(event, 'failed'))
    assert guard.failures == prior and not guard.scope_misses
    settled = len(checks)
    oos = bounded(outside(tmp_path, 'x', 'relative', 'failed'), **bounds)
    if prior == 5:
        with pytest.raises(ValueError, match='^guard:failure_limit$'):
            guard.update(oos)
    else:
        guard.update(oos)  # Negative control: the last unit of budget is still retryable.
    # The terminal failure is still verified and counted before the limit applies.
    assert checks[settled:] == [((), {})] and guard.failures == prior + 1 and guard.scope_misses == 1
    assert not guard.calls and not guard.reads
    assert scope_log(caplog) == [entry('relative', 'failed', True, prior < 5)]
    sanitized(caplog, tmp_path)


@pytest.mark.parametrize('bounds', [{'StartLine': 0}, {'EndLine': -1}, {'ByteOffset': -1},
                                    {'EndLine': None}, {'StartLine': 3, 'EndLine': 2}])
@pytest.mark.parametrize('start', ['pending', 'in_progress'])
@pytest.mark.parametrize('sdk_args', [True, False])
def test_denied_out_of_scope_bad_range(guard, tmp_path, caplog, bounds, start, sdk_args):
    from acp.schema import ToolCallUpdate

    checks = prepare(guard)
    event = bounded(outside(tmp_path, 'x', 'unstaged_in_workspace', start), **bounds)
    guard.update(event)
    call = guard.calls['x']
    assert call.expect_failed and call.out_of_scope == 'unstaged_in_workspace'
    if start == 'in_progress':
        guard.update(advance(event, 'pending'))
    if sdk_args:
        assert permit(guard, event) == 'deny-id'
    else:
        # The parsed SDK model omits args that request() verified on the wire.
        tool = {k: v for k, v in event.items() if k != 'sessionUpdate'}
        tool['status'] = 'pending'
        guard.request(dict(sessionId='s', options=OPTIONS, toolCall=tool))
        parsed = ToolCallUpdate.model_validate({k: v for k, v in tool.items() if k not in ('args', 'name')})
        picked = [SimpleNamespace(kind=o['kind'], option_id=o['optionId']) for o in OPTIONS]
        assert guard.decide('s', parsed, picked) == 'deny-id'
    assert call.phase == 'denied' and not call.granted and call.pending is None
    guard.update(advance(event, 'in_progress'))
    settled = len(checks)
    guard.update(advance(event, 'failed'))
    assert checks[settled:] == [((), {})]
    assert not guard.calls and not guard.reads and guard.failures == 1 and guard.scope_misses == 1
    assert scope_log(caplog) == [entry('unstaged_in_workspace', start, False, True)]
    sanitized(caplog, tmp_path)


@pytest.mark.parametrize('fault,code', [('echo', 'read_bounds'), ('dropped', 'read_bounds'),
    ('changed', 'input_mismatch'), ('location', 'location_shape'), ('decide', 'read_bounds')])
def test_out_of_scope_bad_range_permission_checks(guard, tmp_path, fault, code):
    from acp.schema import ToolCallUpdate

    prepare(guard)
    event = bounded(outside(tmp_path, 'x', 'unstaged_in_workspace'), StartLine=0)
    guard.update(event)
    tool = copy.deepcopy({k: v for k, v in event.items() if k != 'sessionUpdate'})
    if fault == 'echo':
        tool['args']['StartLine'] = False
    elif fault == 'dropped':
        del tool['args']
    elif fault == 'changed':
        tool['rawInput']['StartLine'] = tool['args']['StartLine'] = 1
    elif fault == 'location':
        tool['locations'] = [{'path': str(tmp_path / 'a')}]
    with pytest.raises(ValueError, match=f'^guard:{code}$'):
        guard.request(dict(sessionId='s', options=OPTIONS, toolCall=tool))
        # Wire args cannot vouch for a parsed rawInput that no longer matches them.
        changed = {k: v for k, v in tool.items() if k not in ('args', 'name')}
        changed['rawInput'] = dict(tool['rawInput'], StartLine=1)
        picked = [SimpleNamespace(kind=o['kind'], option_id=o['optionId']) for o in OPTIONS]
        guard.decide('s', ToolCallUpdate.model_validate(changed), picked)
    call = guard.calls['x']
    assert call.phase == 'pending' and not call.granted and not guard.reads and not guard.failures


@pytest.mark.parametrize('end', ['unfinished', 'completed'])
@pytest.mark.parametrize('denied', [False, True])
def test_out_of_scope_bad_range_never_succeeds(guard, tmp_path, caplog, end, denied):
    prepare(guard)
    event = bounded(outside(tmp_path, 'x', 'outside_workspace'), StartLine=0)
    guard.update(event)
    if denied:
        assert permit(guard, event) == 'deny-id'
    if end == 'unfinished':
        with pytest.raises(ValueError, match='^guard:unfinished_call$'):
            guard.result({})
        assert not guard.calls['x'].granted
    else:
        with pytest.raises(ValueError, match='^guard:read_out_of_scope$'):
            guard.update(advance(event, 'completed', content=TEXT))
        assert scope_log(caplog)[-1] == entry('outside_workspace', 'completed', False, False)
    assert not guard.reads and not guard.failures
    sanitized(caplog, tmp_path)
