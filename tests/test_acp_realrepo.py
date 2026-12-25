"""Disposable ACP wire peer; no AGY, external repository, network or live board."""
import json
import os
from pathlib import Path

import pytest
from test_acp_lane import Peer
from test_acp_reads import guard as guard
from test_acp_reads import read
from test_acp_scope import EditPeer, dispatch, install

OLD = b'first\r\nsecond\r\nsame\r\nsame\r\nlast\r\n'
FIX = b'one\r\ntwo\r\nsame\r\nsame\r\nlast\r\n'
PAIR = dict(Target='first\nsecond', Replacement='one\ntwo')
SECRET = 'not-for-the-ledger'


def artifact(result):
    return Path(os.environ['HERMES_HOME']) / 'plugin-data/hermes-teammates/artifacts' / result['run_id']


class Batch(EditPeer):
    """Issue multiple pending calls before receiving any permission replies."""
    fault = ''
    retry = ''
    overlap = ''
    offsets = False
    multi = False

    def begin(self):
        self.calls_by_id = {}
        self.granted = set()
        if self.retry == 'authorized':
            self.ask(self.edit('miss', 'a.txt', Target='not present', Replacement='replacement'))
            return
        if self.retry or self.offsets or self.overlap or self.fault == 'keys':
            self.read_call = read(self.stage, 'r', 'spec.txt', StartLine=900, EndLine=990, ByteOffset=47000)
            self.read_call.pop('sessionUpdate')
            self.read_call['locations'][0]['line'] = 900
            if self.fault == 'keys':
                self.read_call['rawInput'][SECRET] = SECRET
            self.event('tool_call', self.read_call)
            if not self.overlap:
                self.event('tool_call_update', dict(self.read_call, status='failed' if self.retry else 'completed'))
        if self.retry:
            for n in range(8 if self.retry == 'cap' else 1):
                miss = self.edit('miss' + str(n), 'a.txt', Target=self.retry, Replacement='x')
                self.event('tool_call', miss)
                if self.retry == 'mutation':
                    (self.stage / 'a.txt').write_bytes(b'not authorized')
                self.event('tool_call_update', dict(miss, status='failed', rawOutput=SECRET))
            if self.retry == 'only':
                return Peer.write(self, self.turn)
        raw = dict(Edits=[PAIR, dict(Target='last', Replacement='end')]) if self.multi else PAIR
        edit = self.edit('a', 'a.txt', **raw)
        if self.offsets:
            edit['locations'][0]['line'] = 1
        self.ask(edit)
        if self.overlap:
            other = {'same': 'a.txt', 'outside': 'spec.txt'}.get(self.overlap, 'b.txt')
            self.ask(self.edit('b', other, Target='last', Replacement='end'))

    def edit(self, key, name, **fields):
        path = str(self.stage / name)
        raw = dict(Path=path, **fields)
        return dict(toolCallId=key, kind='edit', name='edit_file', title='Edit', status='in_progress',
                    rawInput=raw, args=raw.copy(), locations=[dict(path=path)])

    def ask(self, tool):
        key = tool['toolCallId']
        self.calls_by_id[key] = tool
        self.event('tool_call', tool)
        pending = dict(tool, status='pending')
        self.event('tool_call_update', pending)
        raw = tool['rawInput']
        diffs = [dict(type='diff', path=raw['Path'], oldText=h['Target'], newText=h['Replacement'])
                 for h in raw.get('Edits', [raw])]
        options = [dict(kind=k, optionId=k + key, name=k) for k in ('allow_once', 'reject_once')]
        request = dict(pending, content=diffs)
        if self.overlap == 'swapped' and key == 'b':
            request['toolCallId'] = 'a'
        self.send(id=key, method='session/request_permission',
                  params=dict(sessionId=self.session, toolCall=request, options=options))

    def write(self, data):
        frame = json.loads(data)
        if frame.get('method') == 'session/prompt':
            self.turn = data
            return self.begin()
        if 'method' in frame:
            return Peer.write(self, data)
        key = frame['id']
        choice = frame['result']['outcome'].get('optionId', 'cancelled')
        self.decisions.append(choice)
        if choice == 'allow_once' + key:
            self.granted.add(key)
        if key == 'miss' and key in self.granted:
            failed = self.calls_by_id.pop(key)
            self.event('tool_call_update', failed)
            self.event('tool_call_update', dict(failed, status='failed', rawOutput=SECRET))
            self.ask(self.edit('a', 'a.txt', **PAIR))
            return
        if len(self.decisions) != len(self.calls_by_id) + int(self.retry == 'authorized'):
            return
        ends: list[dict] = []
        for key in reversed(self.calls_by_id):
            tool = self.calls_by_id[key]
            if key not in self.granted:
                continue
            self.event('tool_call_update', tool)
            path = Path(tool['rawInput']['Path'])
            before = path.read_bytes()
            after = before.replace(b'first\r\nsecond', b'one\r\ntwo') if key == 'a' else before
            if self.multi or key == 'b':
                after = after.replace(b'last', b'end')
            if self.fault == 'extra':
                (self.stage / 'hidden').write_bytes(b'hidden')
            if self.fault == 'protected':
                (self.stage / 'spec.txt').write_bytes(b'changed')
            if self.fault == 'failed':
                self.event('tool_call_update', dict(tool, status='failed', rawOutput=SECRET))
                continue
            written = {'nul': b'\0', 'invalid': b'\xff', 'noop': before}.get(self.fault, after)
            path.write_bytes(b'x' * 1048577 if self.fault == 'large' else written)
            diff = dict(type='diff', path=str(path), oldText=before.decode(), newText=after.decode())
            ends.append(dict(tool, status='completed', content=[diff], rawOutput={}))
        # Both writes are already on disk when the observer sees either completion.
        if self.overlap:
            self.event('tool_call_update', dict(self.read_call, status='completed'))
        for end in ends:
            self.event('tool_call_update', end)
        Peer.write(self, self.turn)


@pytest.fixture
def batch(desk, tmp_path, project_repo):
    src = tmp_path / 'src'
    src.mkdir()
    original = {'a.txt': OLD, 'b.txt': OLD, 'spec.txt': SECRET.encode()}
    for name, content in original.items():
        (src / name).write_bytes(content)
    desk.peer = Batch()
    install(desk, tmp_path, 'scoped_write', desk.peer)
    desk.args.update(source_root=project_repo(src), writable_paths=['a.txt', 'b.txt'], read_paths=['spec.txt'])
    yield desk
    assert not desk.prompts and not desk.rig.lifecycle.requests
    assert all((src / name).read_bytes() == content for name, content in original.items())


@pytest.mark.parametrize('scenario', ['single', 'offsets', 'multi', 'missing', 'same', 'parallel', 'same-file'])
def test_verified_review(batch, scenario):
    peer = batch.peer
    peer.multi = scenario == 'multi'
    peer.offsets = scenario == 'offsets'
    if scenario in ('missing', 'same'):
        peer.retry = scenario
    if scenario in ('parallel', 'same-file'):
        peer.overlap = 'same' if scenario == 'same-file' else 'different'
    result = dispatch(batch)
    assert result['kanban_outcome'] == 'review', result
    assert sorted(peer.decisions) == (['allow_oncea', 'allow_onceb'] if peer.overlap else ['allow_oncea'])
    bundle = artifact(result)
    expected = FIX.replace(b'last', b'end') if peer.multi or scenario == 'same-file' else FIX
    assert (bundle / 'staged/a.txt').read_bytes() == expected
    patch = (bundle / 'changes.diff').read_bytes()
    assert b'-first\r\n-second\r\n+one\r\n+two\r\n' in patch and b'spec.txt' not in patch
    if scenario == 'parallel':
        assert (bundle / 'staged/b.txt').read_bytes() == OLD.replace(b'last', b'end')


@pytest.mark.parametrize('case', ['outside', 'swapped', 'keys', 'cap', 'mutation', 'only', 'failed',
                                  'noop', 'protected', 'extra', 'nul', 'large', 'invalid'])
def test_no_publication_and_sanitized_ledger(batch, case):
    if case in ('outside', 'swapped'):
        batch.peer.overlap = case
    elif case in ('mutation', 'cap', 'only'):
        batch.peer.retry = case
    else:
        batch.peer.fault = case
    result = dispatch(batch)
    assert result['kanban_outcome'] == 'blocked' and not artifact(result).exists()
    assert 'allow_onceb' not in batch.peer.decisions
    with batch.rig.store() as store:
        error = store.get(result['run_id'], 'owner')['error']
    assert 'guard:' in error and SECRET not in error and 'first' not in error and 'a.txt' not in error
    if case == 'keys':
        assert 'guard:read_extra_keys' in error
    if case == 'outside':
        assert 'guard:edit_out_of_scope' in error


@pytest.mark.parametrize('offset,line', [(-1, 1), (True, 1), (1.0, 1), (1, False), (1, 0), (1, -2)])
def test_invalid_offset_and_location(guard, tmp_path, offset, line):
    event = read(tmp_path, 'r', 'a', ByteOffset=offset)
    event['locations'][0]['line'] = line
    if offset == -1:
        # An invalid integer offset may only proceed to an AGY failure.
        guard.update(event)
        with pytest.raises(ValueError, match='^guard:read_bounds$'):
            guard.update(dict(event, sessionUpdate='tool_call_update', status='completed'))
    else:
        reason = 'location_shape' if type(offset) is int else 'read_bounds'
        with pytest.raises(ValueError, match=f'^guard:{reason}$'):
            guard.update(event)


@pytest.mark.parametrize('hunks', [[], [{}], [dict(PAIR, extra=True)], [dict(PAIR, Target='')],
                                   [dict(PAIR, Replacement=42)], [PAIR, dict(PAIR, Replacement='\0')]])
def test_malformed_edits(guard, tmp_path, hunks):
    event = read(tmp_path, 'x', 'a', Edits=hunks)
    with pytest.raises(ValueError):
        guard.update(dict(event, kind='edit', name='edit_file'))


def test_read_only_can_retry_past_eof(desk, tmp_path, project_repo):
    class Reader(EditPeer):
        def write(self, data):
            if json.loads(data).get('method') == 'session/prompt':
                for key, start, status in [('past', 900, 'failed'), ('ok', 1, 'completed')]:
                    event = read(self.stage, key, 'a.txt', StartLine=start, ByteOffset=0)
                    event.pop('sessionUpdate')
                    self.event('tool_call', event)
                    self.event('tool_call_update', dict(event, status=status))
            Peer.write(self, data)

    src = tmp_path / 'src'
    src.mkdir()
    (src / 'a.txt').write_bytes(OLD)
    peer = Reader()
    peer.reply = 'Read the first line.'
    install(desk, tmp_path, 'read_only', peer)
    desk.args.update(source_root=project_repo(src), read_paths=['a.txt'])
    assert dispatch(desk)['kanban_outcome'] == 'review'
    assert not peer.decisions and (src / 'a.txt').read_bytes() == OLD


@pytest.mark.parametrize('change', ['bool', 'different', 'dropped'])
def test_offset_echo_must_match(guard, tmp_path, change):
    guard.update(read(tmp_path, 'r', 'a', ByteOffset=0))
    end = read(tmp_path, 'r', 'a', True, ByteOffset=0)
    if change == 'bool':
        end['args']['ByteOffset'] = False
    elif change == 'different':
        end['rawInput']['ByteOffset'] = 1
    else:
        del end['rawInput']['ByteOffset']
    with pytest.raises(ValueError):
        guard.update(end)


def test_granted_but_failed_edit_can_retry(batch):
    batch.peer.retry = 'authorized'
    result = dispatch(batch)
    assert result['kanban_outcome'] == 'review'
    assert batch.peer.decisions == ['allow_oncemiss', 'allow_oncea']
    assert (artifact(result) / 'staged/a.txt').read_bytes() == FIX


def test_read_permission_is_bound_to_offset_and_id(guard, tmp_path):
    from threading import Event
    from types import SimpleNamespace

    from acp.schema import ToolCallUpdate

    guard.cancel = Event()
    event = read(tmp_path, 'r', 'a', ByteOffset=12)
    guard.update(event)
    guard.update(dict(event, sessionUpdate='tool_call_update', status='pending'))
    wire = dict(event, status='pending')
    opts = [dict(kind=s, optionId=s) for s in ('allow_once', 'reject_once')]
    guard.request(dict(sessionId='s', toolCall=wire, options=opts))
    parsed = ToolCallUpdate.model_validate(wire)
    options = [SimpleNamespace(kind=o['kind'], option_id=o['optionId']) for o in opts]
    assert guard.decide('s', parsed, options) == 'allow_once'
    guard.update(read(tmp_path, 'r', 'a', True, ByteOffset=12))
    assert guard.phase == 'idle' and guard.reads == {'a'}
