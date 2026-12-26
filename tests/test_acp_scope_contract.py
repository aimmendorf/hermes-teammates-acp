"""The private ACP scope contract: real in-memory wire peers and first-strike refusals."""
import asyncio
import builtins
import json
import os
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace

import pytest
from test_acp_freeform import coding
from test_acp_lane import CAPTURES, Peer, lane
from test_acp_scope import dispatch, install, writer
from test_acp_sessions import REVISION, attach, brief, reader

# Expose the shared peer fixtures for pytest discovery.
__all__ = ['coding', 'lane', 'reader', 'writer']


def check_scope_note(peer, result, mode):
    assert result['kanban_outcome'] == 'review' and result['session_mode'] == mode
    sent = brief(peer)
    assert sent['staged_paths'] == {name: (peer.stage / name).as_posix()
                                    for name in sent['read_paths'] + sent['writable_paths']}
    if mode == 'forked':
        assert 'ignore earlier temp paths' in sent['session_note']
        assert 'staged_paths verbatim' in sent['session_note']
    else:
        assert 'session_note' not in sent
    note = sent['scope_note']
    for phrase in ('only', 'exact absolute', 'staged_paths', 'verbatim', 'read_file', 'existing',
                   'writable_paths', 'relative', 'original', 'unstaged', 'abort'):
        assert phrase in note.lower()


def test_reader_contract(reader, tmp_path):
    first = dispatch(reader)
    peer = attach(reader, tmp_path)
    second = dispatch(reader, **REVISION)
    check_scope_note(reader.peer, first, 'fresh')
    check_scope_note(peer, second, 'forked')


def test_writer_contract(coding):
    ops = coding.peer.ops.copy()
    check_scope_note(coding.peer, dispatch(coding), 'fresh')
    coding.peer.ops = ops
    check_scope_note(coding.peer, dispatch(coding, **REVISION), 'forked')


def test_fixture_has_no_scope_note(writer):
    assert dispatch(writer)['kanban_outcome'] == 'review'
    sent = brief(writer.peer)
    assert 'edit_plan' in sent and 'scope_note' not in sent


def test_tool_free_has_no_scope_note(lane):
    assert dispatch(lane)['kanban_outcome'] == 'review'
    assert not {'staged_paths', 'scope_note'} & brief(lane.peer).keys()


@pytest.mark.parametrize('access', ['web_only', 'public_only'])
def test_public_brief_unchanged(desk, tmp_path, access):
    from hermes_teammates.acp_lifecycle import _Attempt

    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, access, peer)
    desk.args.update(goal='Public question', public_brief='Public facts')
    if access == 'web_only':
        assert dispatch(desk)['kanban_outcome'] == 'review'
    else:
        # Public-only isn't an admitted ACP route. Exercise the serializer without widening admission.
        runner = desk.rig.host.acp
        plan = dict(desk.rig.raw['teammates']['worker'], goal='Public question', public_brief='Public facts',
                    source_snapshot={}, tools=[], writable_paths=[])
        assert not runner.supports(plan)
        asyncio.run(runner._turn(_Attempt(None, runner.binding), plan))
    assert brief(peer) == {'goal': 'Public question', 'instructions': 'Public facts'}


@pytest.fixture
def boundary():
    from hermes_teammates.acp_scope import EditGuard

    # Exercise Windows syntax on every CI runner, without accessing these paths.
    root = PureWindowsPath('C:/private-work/stage')
    plan = {
        'access': 'scoped_write', 'writable_paths': ['new.txt', 'src/file.txt'], 'read_paths': ['ref.txt'],
        'source_snapshot': {'new.txt': {'absent': True}, 'src/file.txt': {}, 'ref.txt': {}},
    }
    return EditGuard(SimpleNamespace(path=root, plan=plan, expected={'src/file.txt': b'private-bytes',
                                                                  'ref.txt': b'ref'}), None)


def check_warning(caplog, kind, category, count, reads, *frames):
    records = [r for r in caplog.records if r.name == 'hermes_teammates.acp_scope']
    assert len(records) == len(frames)
    for record, (status, single, retryable) in zip(records, frames):
        assert record.levelname == 'WARNING' and not record.args and not record.exc_info and not record.stack_info
        actual = json.loads(record.getMessage())
        assert actual == {
            'event': 'guard_out_of_scope', 'kind': kind, 'category': category, 'status': status,
            'single_frame': single, 'staged_count': count, 'has_read_paths': reads, 'retryable': retryable,
        }
        assert type(actual['staged_count']) is int
        assert actual['single_frame'] is single and actual['has_read_paths'] is reads
        assert actual['retryable'] is retryable
    assert not any(s in caplog.text for s in ('private-', 'sentinel', 'file.txt', 'new.txt', 'ref.txt'))


FIRST_SIGHT = [
    ('read', 'C:/private-work/stage/new.txt', 'absent_new_file'),
    ('edit', 'C:/private-work/stage/ref.txt', 'read_only_edit'),
    ('read', '', 'empty_or_whitespace'),
    ('edit', ' \t\n', 'empty_or_whitespace'),
    ('read', r'\\sentinel\share\file.txt', 'unc_or_device'),
    ('edit', '//sentinel/share/file.txt', 'unc_or_device'),
    ('read', r'\\?\C:\private-work\stage\src\file.txt', 'unc_or_device'),
    ('read', r'\\.\sentinel', 'unc_or_device'),
    ('edit', r'\??\C:\sentinel', 'unc_or_device'),
    ('read', 'src/file.txt', 'relative'),
    ('edit', r'C:src\file.txt', 'relative'),
    ('read', '/C:/private-work/stage/src/file.txt', 'case_or_sep_variant'),
    ('edit', 'c:/PRIVATE-work/stage/Src/File.txt', 'case_or_sep_variant'),
    ('read', r'C:\private-work\stage/src/file.txt', 'case_or_sep_variant'),
    ('edit', r'C:/private-work/stage/src\file.txt', 'case_or_sep_variant'),
    ('read', 'C:/private-work/stage/src/../ref.txt', 'traversal_in_workspace'),
    ('edit', r'C:\private-work\stage\..\sentinel', 'traversal_in_workspace'),
    ('read', 'C:/private-work/stage/sentinel.txt', 'unstaged_in_workspace'),
    ('edit', 'C:/private-work/stage-other/file.txt', 'outside_workspace'),
    ('read', 'D:/private-work/stage/src/file.txt', 'outside_workspace'),
    ('edit', '/sentinel/file.txt', 'outside_workspace'),
]


def no_io(monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail('filesystem lookup in scope classification')

    for owner, names in [(os, ('stat', 'lstat', 'scandir', 'listdir', 'readlink')),
                         (Path, ('resolve', 'stat', 'open')), (builtins, ('open',))]:
        for name in names:
            monkeypatch.setattr(owner, name, fail)


@pytest.mark.parametrize('kind,path,category', FIRST_SIGHT)
def test_first_strike_is_lexical(boundary, caplog, monkeypatch, kind, path, category):
    # A completed read and any freeform out-of-scope edit are fatal at first sight.
    status = 'completed' if kind == 'read' else 'in_progress'
    tool = {
        'kind': kind, 'toolCallId': 'private-id', 'rawOutput': 'private-output', 'title': 'private-title',
        'sessionUpdate': 'tool_call', 'status': status, 'rawInput': {'Path': path},
    }
    with monkeypatch.context() as m:
        no_io(m)
        with pytest.raises(ValueError, match=f'^guard:{kind}_out_of_scope$'):
            boundary.update(tool)
    assert not boundary.calls and not boundary.reads and not boundary.seen and not boundary.failures
    check_warning(caplog, kind, category, 3, True, (status, kind == 'read', False))


@pytest.mark.parametrize('kind,path,category', [c for c in FIRST_SIGHT if c[0] == 'read'])
def test_soft_first_sight_is_lexical(boundary, caplog, monkeypatch, kind, path, category):
    # An unfinished freeform read is tracked under a marker, without a name or any path lookup.
    tool = {'kind': kind, 'sessionUpdate': 'tool_call', 'status': 'in_progress', 'rawInput': {'Path': path}}
    with monkeypatch.context() as m:
        no_io(m)
        call = boundary.proposal(tool)
    assert call.out_of_scope == category and call.name is None and call.expect_failed and not call.granted
    assert call.raw == {'Path': path} and not boundary.reads and boundary.scope_misses == 1
    check_warning(caplog, kind, category, 3, True, ('in_progress', False, True))


@pytest.mark.parametrize('state,frame,expected,single,soft', [
    ('pending', 'tool_call', 'pending', False, True),
    ('in_progress', 'tool_call', 'in_progress', False, True),
    ('completed', 'tool_call', 'completed', True, False),
    ('failed', 'tool_call', 'failed', True, True),
    ('failed', 'tool_call_update', 'failed', False, False),
    ('private-status', 'tool_call', 'other', False, False),
    (['private-status'], 'tool_call', 'other', False, False),
])
def test_refusal_metadata(boundary, caplog, state, frame, expected, single, soft):
    boundary.workspace.plan['read_paths'] = []
    tool = {'kind': 'read', 'status': state, 'sessionUpdate': frame, 'rawInput': {'Path': 'sentinel'}}
    if soft:
        call = boundary.proposal(tool)
        assert call.out_of_scope == 'relative' and call.name is None
    else:
        with pytest.raises(ValueError, match='^guard:read_out_of_scope$'):
            boundary.proposal(tool)
    check_warning(caplog, 'read', 'relative', 3, False, (expected, single, soft))


def test_fixed_plan_read_refusal_is_fatal(boundary, caplog):
    boundary.steps = [{'path': 'src/file.txt'}]
    tool = {'kind': 'read', 'status': 'pending', 'sessionUpdate': 'tool_call', 'rawInput': {'Path': 'sentinel'}}
    with pytest.raises(ValueError, match='^guard:read_out_of_scope$'):
        boundary.proposal(tool)
    assert not boundary.scope_misses
    check_warning(caplog, 'read', 'relative', 3, True, ('pending', False, False))


@pytest.mark.parametrize('kind,category', [('read', 'unstaged_in_workspace'), ('edit', 'read_only_edit')])
def test_dispatch_refuses_without_disclosure(reader, caplog, kind, category):
    reader.peer.violation = kind
    result = dispatch(reader)
    assert result['kanban_outcome'] == 'blocked'
    with reader.rig.store() as store:
        error = store.get(result['run_id'], 'owner')['error']
    assert error == f'Unverified ACP turn: guard:{kind}_out_of_scope'
    if kind == 'read':
        # Tracked when started, fatal as soon as the peer reports a successful read.
        check_warning(caplog, kind, category, 1, True, ('in_progress', False, True),
                      ('completed', False, False))
    else:
        check_warning(caplog, kind, category, 1, True, ('in_progress', False, False))
    assert all(s not in caplog.text for s in (reader.peer.stage.name, 'rules.txt', 'private.txt', 'sensitive fixture'))


@pytest.mark.parametrize('kind', ['read', 'edit', 'read-failed'])
def test_writer_stops_on_first_scope_violation(coding, caplog, kind):
    injected = []
    coding.args['writable_paths'].append('new.txt')

    def inject(event, tool):
        if event != 'tool_call:in_progress' or tool['kind'] != 'edit':
            return
        injected.append(event)
        if kind == 'edit':
            tool['rawInput']['Path'] = 'logic.py'
        else:
            path = (coding.peer.stage / 'new.txt').as_posix()
            frame = {
                'sessionUpdate': 'tool_call', 'kind': 'read', 'name': 'read_file', 'title': 'private-title',
                'toolCallId': 'private-id', 'status': 'failed' if kind == 'read-failed' else 'completed',
                'rawInput': {'Path': path}, 'locations': [{'path': path}], 'rawOutput': 'private-output',
            }
            coding.peer.send(method='session/update', params={'sessionId': coding.peer.session, 'update': frame})

    coding.peer.mutate = inject
    result = dispatch(coding)
    assert injected == ['tool_call:in_progress']
    if kind == 'read-failed':
        # A failed freeform read of the absent new file is a counted retry, not a violation.
        assert result['kanban_outcome'] == 'review', result.get('error')
        assert coding.peer.decisions == ['allow_once']
        check_warning(caplog, 'read', 'absent_new_file', 3, True, ('failed', True, True))
        assert coding.peer.stage.name not in caplog.text
        return
    assert result['kanban_outcome'] == 'blocked'
    assert 'allow_once' not in coding.peer.decisions
    with coding.rig.store() as store:
        error = store.get(result['run_id'], 'owner')['error']
    assert error == f'Unverified ACP turn: guard:{kind}_out_of_scope'
    if kind == 'read':
        check_warning(caplog, kind, 'absent_new_file', 3, True, ('completed', True, False))
    else:
        check_warning(caplog, kind, 'relative', 3, True, ('in_progress', False, False))
    assert 'logic.py' not in caplog.text and coding.peer.stage.name not in caplog.text


def test_missing_staged_edit_is_not_a_creation(boundary, caplog):
    del boundary.workspace.expected['src/file.txt']
    tool = {'kind': 'edit', 'status': 'pending', 'rawInput': {'Path': 'C:/private-work/stage/src/file.txt'}}
    with pytest.raises(ValueError, match='^guard:edit_out_of_scope$'):
        boundary.proposal(tool)
    check_warning(caplog, 'edit', 'unstaged_in_workspace', 3, True, ('pending', False, False))


def test_exact_read_is_silent(boundary, caplog):
    path = 'C:/private-work/stage/src/file.txt'
    call = boundary.proposal({'kind': 'read', 'status': 'in_progress', 'rawInput': {'Path': path}})
    assert call.name == 'src/file.txt' and not caplog.records
