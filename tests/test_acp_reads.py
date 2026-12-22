"""Read batches: independent wire identities; exact plans keep exclusive writes."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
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
    {'Target': 'old'}, {'Offset': 5}])
def test_untrusted_bounds(guard, tmp_path, bounds):
    with pytest.raises(ValueError):
        guard.update(read(tmp_path, 'r', 'a', **bounds))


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
