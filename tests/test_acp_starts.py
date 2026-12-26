"""ACP start variants through the ordered observer, SDK and actual ledger."""
import json
from pathlib import Path

import pytest
from test_acp_lane import CAPTURES, Peer
from test_acp_reads import guard as guard  # noqa: PLC0414 - pytest fixture
from test_acp_reads import read
from test_acp_scope import dispatch, install
from test_acp_scope import writer as writer  # noqa: PLC0414 - pytest fixture


@pytest.mark.parametrize('mode', ['pending', 'empty', 'diff', 'pending-empty'])
def test_start_variants_still_need_permission(writer, mode):
    def mutate(event, tool):
        if event == 'tool_call:in_progress' and mode != 'empty':
            tool['status'] = 'pending'
        if event.startswith('tool_call') and tool['status'] in ('in_progress', 'pending'):
            if 'empty' in mode:
                tool['content'] = []
            if mode == 'diff' and tool['status'] == 'pending' and tool['kind'] == 'edit':
                raw = tool['rawInput']
                tool['content'] = [{'type': 'diff', 'path': raw['Path'], 'oldText': raw['Target'],
                                    'newText': raw['Replacement']}]
    writer.peer.mutate = mutate
    assert dispatch(writer)['kanban_outcome'] == 'review'
    assert writer.peer.decisions == ['allow_once-id', 'reject_once-id']


@pytest.mark.parametrize('status,reason', [('completed', 'status_completed'), ('failed', 'status_failed'),
                                           ('pending', 'content'), ('in_progress', 'content')])
def test_unsafe_starts_are_sanitized(writer, status, reason):
    def mutate(event, tool):
        if event == 'tool_call:in_progress' and tool['kind'] == 'edit':
            tool.update(status=status, content=[{'type': 'diff', 'path': 'private-marker', 'newText': 'leak'}])
    writer.peer.mutate = mutate
    result = dispatch(writer)
    assert result['kanban_outcome'] == 'blocked' and 'allow_once-id' not in writer.peer.decisions
    with writer.rig.store() as store:
        error = store.get(result['run_id'], 'owner')['error']
    assert error == 'Unverified ACP turn: guard:start_shape:' + reason


@pytest.mark.parametrize('content', [None, {}, '', [{'type': 'terminal', 'terminalId': 'marker'}]])
def test_pending_read_rejects_content(guard, tmp_path, content):
    with pytest.raises(ValueError, match='guard:start_shape:content'):
        guard.update(dict(read(tmp_path, 'r', 'a'), status='pending', content=content))


def test_unknown_start_not_echoed(guard, tmp_path):
    with pytest.raises(ValueError, match='^guard:start_shape:status_other$'):
        guard.update(dict(read(tmp_path, 'r', 'a'), status='peer-marker'))


def test_pending_read_can_repeat_only_before_permission(guard, tmp_path):
    event = dict(read(tmp_path, 'r', 'a'), status='pending', content=[])
    guard.update(event)
    update = dict(event, sessionUpdate='tool_call_update')
    guard.update(update)
    guard.request({'toolCall': event})
    with pytest.raises(ValueError, match='pending_order'):
        guard.update(update)


def _single(stage, key, status='completed'):
    return dict(read(stage, key, 'a', StartLine=1), status=status,
                content=[{'type': 'content', 'content': {'type': 'text', 'text': 'line'}}])


def test_single_frame_read(guard, tmp_path):
    guard.failures = 2
    event = _single(tmp_path, 'r')
    guard.update(event)
    assert guard.reads == {'a'} and guard.failures == 0
    assert guard.seen == {'r'} and not guard.calls
    for kind in ('tool_call', 'tool_call_update'):
        with pytest.raises(ValueError, match='guard:call_id'):
            guard.update(dict(event, sessionUpdate=kind))


def test_single_frame_failure_limit(guard, tmp_path):
    for i in range(5):
        guard.update(_single(tmp_path, str(i), 'failed'))
    assert guard.failures == 5 and len(guard.seen) == 5
    assert not guard.calls and not guard.reads
    with pytest.raises(ValueError, match='guard:failure_limit'):
        guard.update(_single(tmp_path, 'next', 'failed'))


@pytest.mark.parametrize('status', ['completed', 'failed'])
@pytest.mark.parametrize('fault', ['disk', 'scope', 'args', 'diff', 'terminal'])
def test_single_frame_read_guard(guard, tmp_path, status, fault):
    event = _single(tmp_path, 'r', status)
    if fault == 'disk':
        def changed():
            raise OSError('locked')
        guard.workspace.verify = changed
    elif fault == 'scope':
        other = str(tmp_path / 'other')
        event['rawInput']['Path'] = event['args']['Path'] = event['locations'][0]['path'] = other
        if status == 'failed':
            # Freeform: a failed out-of-scope read is a bounded, counted retry.
            guard.update(event)
            assert guard.failures == 1 and guard.scope_misses == 1
            assert not guard.calls and not guard.reads
            return
    elif fault == 'args':
        event['args']['StartLine'] = True
    else:
        event['content'] = [{'type': fault, 'path': 'private-marker'}]
    code = {'disk': 'disk_mismatch', 'scope': 'read_out_of_scope', 'args': 'read_bounds'}
    with pytest.raises(ValueError, match='guard:' + code.get(fault, 'invalid_action')):
        guard.update(event)
    assert not guard.calls and not guard.reads


def test_single_frame_plan_refuses_failure(guard, tmp_path):
    guard.steps = [{'path': 'a'}]
    with pytest.raises(ValueError, match='guard:start_shape:status_failed'):
        guard.update(_single(tmp_path, 'r', 'failed'))


@pytest.mark.parametrize('case', ['completed', 'retry', 'only-failed', 'terminal', 'diff'])
def test_single_frame_assignment(desk, tmp_path, project_repo, case):
    class Single(Peer):
        stage: Path

        def write(self, data):
            if json.loads(data).get('method') == 'session/prompt':
                events = [_single(self.stage, 'success')]
                if case in ('retry', 'only-failed'):
                    events.insert(0, _single(self.stage, 'miss', 'failed'))
                    if case == 'only-failed':
                        events.pop()
                elif case in ('terminal', 'diff'):
                    events[0]['content'] = [{'type': case, 'path': 'private-marker',
                                             'newText': 'x', 'terminalId': 'marker'}]
                for event in events:
                    self.send(method='session/update', params=dict(sessionId=self.session, update=event))
            super().write(data)

    peer = Single(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'read_only', peer)
    root = tmp_path / 'repo'
    root.mkdir()
    (root / 'a').write_bytes(b'line\n')
    desk.args.update(source_root=project_repo(root), read_paths=['a'])
    result = dispatch(desk)
    if case in ('completed', 'retry'):
        assert result['kanban_outcome'] == 'review'
    else:
        assert result['kanban_outcome'] == 'blocked'
        with desk.rig.store() as store:
            error = store.get(result['run_id'], 'owner')['error']
        reason = 'no_completed_read' if case == 'only-failed' else 'invalid_action'
        assert error == 'Unverified ACP turn: guard:' + reason
