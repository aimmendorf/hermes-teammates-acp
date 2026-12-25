"""Read batches: independent wire identities; exact plans keep exclusive writes."""
import json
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
    if fault == 'absent':
        del guard.workspace.expected['a']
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
        guard.update(dict(event, status='failed'))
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
        event = read(tmp_path, '3', 'private')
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
