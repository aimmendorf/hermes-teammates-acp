"""Staged project inputs with a real SDK and local peer. No network or live board."""
import json
from pathlib import Path

import pytest
from test_acp_lane import CAPTURES, Peer


def test_preferences_alongside_credit_lock(tmp_path):
    from hermes_teammates.win_transport import Refused, settings
    path = tmp_path / 'settings.json'
    path.write_text('{"theme":"dark","useG1Credits":false,"ui":{"colors":true}}')
    assert settings(path) == path.read_bytes()
    for unsafe in ['{"useG1Credits":false,"useG1Credits":false}',
                   '{"useG1Credits":false,"useg1credits":true}',
                   '{"useG1Credits":false,"allowNonWorkspaceAccess":true}',
                   '{"useG1Credits":false,"permissions":{"allow":["write_file(*)"]}}',
                   '{"useG1Credits":false,"toolPermission":"always-allow"}', '[]']:
        path.write_text(unsafe)
        with pytest.raises(Refused):
            settings(path)


def test_cli_floor():
    from hermes_teammates import win_transport as wt
    for text in (b'1.6.1', b'1.6.2\r\n', b'1.10.0', b'2.0.0'):
        assert wt.supported_version(text)
    for text in (b'1.6.0', b'0.99.9', b'1.6.1rc', b'garbage', b'01.6.2', b'1.6.1\nextra'):
        assert not wt.supported_version(text)


class Reader(Peer):
    stage: Path
    violation = None

    def write(self, data):
        request = json.loads(data)
        if request.get('method') == 'session/prompt':
            name = str(self.stage / 'rules.txt')
            event = dict(toolCallId='r1', name='read_file', kind='read', title='Read',
                         rawInput={'Path': name}, locations=[{'path': name}])
            for kind, status in [('tool_call', 'in_progress'), ('tool_call_update', 'completed')]:
                self.send(method='session/update', params=dict(sessionId=self.session,
                    update=dict(sessionUpdate=kind, status=status, **event)))
            def invalid(**fields):
                self.send(method='session/update', params=dict(sessionId=self.session,
                    update=dict(sessionUpdate='tool_call', status='in_progress', **fields)))
            if self.violation in ('read', 'read-soft'):
                private = str(self.stage / 'private.txt')
                fields = dict(toolCallId='r2', name='read_file', kind='read', title='Read',
                              rawInput={'Path': private}, locations=[{'path': private}])
                invalid(**fields)
                # A successful out-of-scope read is fatal; a failed one is a bounded retry.
                end = 'completed' if self.violation == 'read' else 'failed'
                self.send(method='session/update', params=dict(sessionId=self.session,
                    update=dict(sessionUpdate='tool_call_update', status=end, **fields)))
            elif self.violation == 'edit':
                invalid(toolCallId='w1', name='edit_file', kind='edit',
                        title='Edit', rawInput=dict(Path=name, Target='rules', Replacement='x'),
                            locations=[{'path': name}])
            elif self.violation == 'mutation':
                (self.stage / 'rules.txt').write_bytes(b'not allowed')
        super().write(data)


@pytest.mark.parametrize('role', ['architect', 'tester', 'debugger', 'reviewer_backup'])
def test_declared_reads_and_excerpts(desk, tmp_path, project_repo, role):
    import yaml
    from test_acp_scope import dispatch, install
    roster = yaml.safe_load((Path(__file__).parents[1] / 'teammates.preview.yaml').read_text())['teammates']
    assert roster[role]['access'] == 'read_only' and roster[role]['route'] == 'agy-acp'
    capture = json.loads(CAPTURES.read_text())['scope']
    capture['confirmed']['model'] = roster[role]['model']
    peer = Reader(capture)
    install(desk, tmp_path, 'read_only', peer)
    desk.rig.raw['teammates'] = roster
    desk.args['teammate'] = role
    base = tmp_path / 'src'
    base.mkdir()
    (base / 'rules.txt').write_bytes(b'rules')
    (base / 'private.txt').write_bytes(b'PRIVATE')
    desk.args.update(source_root=project_repo(base), read_paths=['rules.txt'], context='Explicit excerpt')
    assert desk.stage().get('tools') == ['view_file']
    assert dispatch(desk)['kanban_outcome'] == 'review'
    assert list(peer.stage.iterdir()) == [peer.stage / 'rules.txt']
    brief = json.loads(peer.calls('session/prompt')[0]['prompt'][0]['text'])
    assert brief['context'] == 'Explicit excerpt' and brief['read_paths'] == ['rules.txt']
    assert str(base) not in str(brief) and not desk.prompts


def test_staged_tools_do_not_carry_across_profiles(tmp_path):
    from types import SimpleNamespace

    from hermes_teammates.win_transport import Guard
    for role, tools in [('read_only', ['view_file']), ('read_only', []), ('web_only', [])]:
        import tempfile
        root = Path(tempfile.mkdtemp(dir=tmp_path))
        dummy = SimpleNamespace(config=None, exe=None, env={'SystemRoot': 'unused'})
        guard = Guard(dummy, root, role, tools)
        assert ('tools: [' + ', '.join(tools) + ']') in guard.definition.decode()
        assert 'replace_file_content' not in guard.definition.decode()


@pytest.fixture
def coding(desk, tmp_path, project_repo):
    from test_acp_scope import EditPeer, install

    class Coder(EditPeer):
        ops: list
        outside = None  # Optional unstaged name: ask for, and expect denial of, a read first.

        def deny_read(self):
            path = str(self.stage / self.outside)
            self.read_tool = dict(toolCallId='oos', kind='read', name='read_file', title='Read', status='pending',
                                  rawInput={'Path': path}, args={'Path': path}, locations=[{'path': path}])
            self.event('tool_call', self.read_tool)
            options = [dict(kind=k, optionId=k + '-read', name=k) for k in ('reject_once', 'allow_once')]
            self.send(id='deny-read', method='session/request_permission',
                      params=dict(sessionId=self.session, options=options, toolCall=self.read_tool))

        def begin(self):
            self.path, raw, self.before, self.after = self.ops.pop(0)
            name = 'write_file' if self.before is None else 'edit_file'
            path = str(self.stage / self.path)
            raw = dict(Path=path, **raw)
            key = str(len(self.decisions))
            self.tool = dict(toolCallId=key, kind='edit', name=name, title='Proposal', status='in_progress',
                             locations=[dict(path=path)], rawInput=raw, args=raw)
            self.event('tool_call', self.tool)
            pending = dict(self.tool, status='pending')
            self.event('tool_call_update', pending)
            diff = dict(type='diff', path=path, newText=raw.get('Replacement', raw.get('Content')))
            if self.before is not None:
                diff['oldText'] = raw['Target']
            options = [dict(kind=k, optionId=k, name=k) for k in ('reject_once', 'allow_once')]
            params = dict(sessionId=self.session, options=options, toolCall=dict(pending, content=[diff]))
            self.mutate('permission', params)
            self.send(id='req' + key, method='session/request_permission', params=params)

        def write(self, data):
            frame = json.loads(data)
            if frame.get('method') == 'session/prompt':
                self.turn = data
                if self.outside:
                    self.deny_read()
                else:
                    self.begin()
            elif frame.get('id') == 'deny-read' and 'method' not in frame:
                self.denied.append(frame['result']['outcome'].get('optionId', 'cancelled'))
                self.outside = None
                self.event('tool_call_update', dict(self.read_tool, status='failed', rawOutput='denied'))
                self.begin()
            elif 'method' not in frame:
                answer = frame['result']['outcome'].get('optionId', 'cancelled')
                self.decisions.append(answer)
                self.event('tool_call_update', self.tool)
                if answer == 'allow_once':
                    path = self.stage / self.path
                    path.write_bytes(self.after.encode())
                    diff = dict(type='diff', path=str(path), newText=self.after)
                    if self.before is not None:
                        diff['oldText'] = self.before
                    self.event('tool_call_update', dict(self.tool, status='completed', content=[diff]))
                else:
                    self.event('tool_call_update', dict(self.tool, status='failed'))
                if self.ops and answer == 'allow_once':
                    self.begin()
                else:
                    self.mutate('end', {})
                    Peer.write(self, self.turn)
            else:
                Peer.write(self, data)

    desk.source = tmp_path / 'repo'
    desk.source.mkdir()
    (desk.source / 'logic.py').write_bytes(b'return_value = 0\n')
    (desk.source / 'contract.txt').write_bytes(b'Use the right return value.')
    desk.peer = Coder()
    desk.peer.denied = []
    desk.peer.reply = 'Updated the implementation.'
    desk.peer.ops = [('logic.py', dict(Target='= 0', Replacement='= 17'), 'return_value = 0\n', 'return_value = 17\n')]
    install(desk, tmp_path, 'scoped_write', desk.peer)
    desk.args.update(goal='Fix the implementation.', source_root=project_repo(desk.source),
                     writable_paths=['logic.py'], read_paths=['contract.txt'], context='A small program.')
    yield desk
    assert not desk.prompts and not desk.rig.lifecycle.requests
    assert (desk.source / 'logic.py').read_bytes() == b'return_value = 0\n'
    assert (desk.source / 'contract.txt').read_bytes() == b'Use the right return value.'


def test_worker_chooses_multiple_edits(coding):
    from test_acp_scope import dispatch
    coding.peer.ops.append(('logic.py', dict(Target='17', Replacement='42'),
                            'return_value = 17\n', 'return_value = 42\n'))
    result = dispatch(coding)
    assert result['kanban_outcome'] == 'review', result
    assert coding.peer.decisions == ['allow_once', 'allow_once']
    assert '+return_value = 42' in result['summary']
    prompt = json.loads(coding.peer.calls('session/prompt')[0]['prompt'][0]['text'])
    assert prompt['read_paths'] == ['contract.txt'] and prompt['writable_paths'] == ['logic.py']
    assert 'edit_plan' not in prompt and '17' not in prompt['goal']


def test_freeform_create_and_edit(coding):
    from test_acp_scope import dispatch
    coding.args['writable_paths'].append('tests/test_new.py')
    text = 'assert 1 == 1\n'
    coding.peer.ops.append(('tests/test_new.py', dict(Content=text, Overwrite=False), None, text))
    assert 'write_to_file' in coding.stage().get('tools', [])
    result = dispatch(coding)
    assert result['kanban_outcome'] == 'review', result
    assert '--- /dev/null\n+++ b/tests/test_new.py' in result['summary']
    assert not (coding.source / 'tests').exists()
    assert coding.peer.decisions == ['allow_once', 'allow_once']


@pytest.mark.parametrize('case', ['stale', 'scope', 'wrong_content', 'hidden', 'extra', 'ungranted', 'absent_read', 'overlap', 'alias'])
def test_freeform_boundaries(coding, case):
    from test_acp_scope import dispatch
    if case in ('stale', 'absent_read', 'overlap', 'alias'):
        before = coding.snapshot()
        if case == 'stale':
            coding.args['writable_paths'].append('new.txt')
            ref = coding.stage()['preview_id']
            (coding.source / 'new.txt').write_text('someone else created this')
            assert not coding.call(preview_id=ref)['ok']
        elif case == 'absent_read':
            assert not coding.stage(read_paths=['missing.txt'])['ok']
        elif case == 'overlap':
            assert not coding.stage(read_paths=['logic.py'])['ok']
        else:
            assert not coding.stage(writable_paths=['.git/new', 'file'])['ok']
        assert coding.snapshot() == before and not coding.peer.requests
        return
    if case == 'scope':
        coding.peer.ops = [('contract.txt', dict(Target='Use', Replacement='Ignore'),
                            'Use the right return value.', 'Ignore the right return value.')]
    if case == 'ungranted':
        coding.peer.ops = [('other.py', dict(Content='bad', Overwrite=False), None, 'bad')]
    if case == 'wrong_content':
        coding.peer.ops = [('logic.py', dict(Target='= 0', Replacement='= 17'),
                            'return_value = 0\n', 'unannounced change')]
    def mutate(event, payload):
        if case == 'hidden' and event == 'permission':
            payload['toolCall']['rawInput']['Replacement'] = 'tampered'
        if case == 'extra' and event == 'end':
            (coding.peer.stage / 'another').write_text('unreported')
    coding.peer.mutate = mutate
    assert dispatch(coding)['kanban_outcome'] == 'blocked'
    if case in ('scope', 'ungranted', 'hidden'):
        assert 'allow_once' not in coding.peer.decisions


@pytest.mark.parametrize('value', [True, 0, None, 'false'])
def test_never_allow_overwrite(coding, value):
    from test_acp_scope import dispatch
    coding.args['writable_paths'] = ['new.py']
    coding.peer.ops = [('new.py', dict(Content='x', Overwrite=value), None, 'x')]
    assert dispatch(coding)['kanban_outcome'] == 'blocked'
    assert coding.peer.decisions == ['cancelled']
    assert not (coding.source / 'new.py').exists()


@pytest.mark.parametrize('violation', ['read', 'edit', 'mutation', 'read-soft'])
def test_reader_cannot_expand_scope_after_valid_read(desk, tmp_path, project_repo, violation):
    from test_acp_scope import dispatch, install
    peer = Reader(json.loads(CAPTURES.read_text())['scope'])
    peer.violation = violation
    install(desk, tmp_path, 'read_only', peer)
    source = tmp_path / 'repo'
    source.mkdir()
    (source / 'rules.txt').write_bytes(b'rules')
    (source / 'private.txt').write_bytes(b'SECRET')
    desk.args.update(source_root=project_repo(source), read_paths=['rules.txt'])
    # Only a failed out-of-scope read may be retried; it is never staged or granted.
    expected = 'review' if violation == 'read-soft' else 'blocked'
    assert dispatch(desk)['kanban_outcome'] == expected
    assert not (peer.stage / 'private.txt').exists()
    assert (source / 'rules.txt').read_bytes() == b'rules'
    assert not desk.prompts and not desk.rig.lifecycle.requests


@pytest.mark.parametrize('paths', [['../x'], ['new.py:data'], ['tests/'], ['tests/*.py'],
                                   ['aux.py'], ['nested', 'nested/x.py'], ['X.py', 'x.py'],
                                   ['logic.py/other'], ['.git/config'], ['contract.txt']])
def test_creation_names_must_be_exact_and_disjoint(coding, paths):
    before = coding.snapshot()
    assert not coding.call(writable_paths=paths)['ok']
    assert before == coding.snapshot() and not coding.peer.requests


def test_freeform_revision_rebinds_source_and_context(coding):
    from test_acp_scope import dispatch
    assert dispatch(coding)['kanban_outcome'] == 'review'
    coding.peer.ops = [('logic.py', dict(Target='= 0', Replacement='= 33'),
                        'return_value = 0\n', 'return_value = 33\n')]
    result = dispatch(coding, name='teammate_request_changes', feedback='Revise again.', context='New brief')
    assert result['kanban_outcome'] == 'review' and '+return_value = 33' in result['summary']
    brief = json.loads(coding.peer.calls('session/prompt')[-1]['prompt'][0]['text'])
    assert brief['context'] == 'New brief' and brief['read_paths'] == ['contract.txt']
    assert brief['feedback'] == 'Revise again.' and 'edit_plan' not in brief
    assert len(coding.snapshot()['task_runs']) == 2


def test_public_research_cannot_import_project_files(desk, tmp_path, project_repo):
    from test_acp_scope import install
    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'web_only', peer)
    root = tmp_path / 'repo'
    root.mkdir()
    (root / 'rules.txt').write_bytes(b'not public')
    before = desk.snapshot()
    assert not desk.call(source_root=project_repo(root), read_paths=['rules.txt'], public_brief='public')['ok']
    assert before == desk.snapshot() and not peer.requests


def test_assignment_guidance_describes_autonomous_scope(coding, plugin):
    from hermes_teammates.teammates_config import parse
    for name in ('teammate_assign', 'teammate_request_changes'):
        props = coding.tools.schema(name)['parameters']['properties']
        assert 'read_paths' in props and 'new files' in props['writable_paths']['description']
        assert 'Omit' in props['edit_plan']['description']
    settings = parse(coding.rig.raw)
    settings['lane'] = 'x' * 78
    hint = plugin.lane_hint(settings)
    assert 'read_paths' in hint and 'Omit edit_plan' in hint
    assert len(hint) <= plugin.LANE_HINT_MAX_CHARS


def test_edit_after_creation_in_one_prompt(coding):
    from test_acp_realrepo import artifact
    from test_acp_scope import dispatch

    coding.args['writable_paths'] = ['new.txt']
    coding.peer.ops = [('new.txt', {'Content': 'draft\n', 'Overwrite': False}, None, 'draft\n'),
                       ('new.txt', {'Target': 'draft', 'Replacement': 'final'}, 'draft\n', 'final\n')]
    result = dispatch(coding)
    assert result['kanban_outcome'] == 'review', result.get('error')
    assert coding.peer.decisions == ['allow_once', 'allow_once']
    assert len(coding.peer.calls('session/prompt')) == 1
    assert 'created: new.txt' in result['summary']
    root = artifact(result)
    assert (root / 'staged/new.txt').read_bytes() == b'final\n'
    diff = (root / 'changes.diff').read_text(encoding='utf-8')
    assert '--- /dev/null\n+++ b/new.txt' in diff and '+final\n' in diff and 'draft' not in diff
    assert not (coding.source / 'new.txt').exists()


def test_duplicate_create_in_one_prompt(coding):
    from test_acp_scope import dispatch

    coding.args['writable_paths'] = ['new.txt']
    coding.peer.ops = [('new.txt', {'Content': 'draft', 'Overwrite': False}, None, 'draft')] * 2
    result = dispatch(coding)
    assert result['kanban_outcome'] == 'blocked'
    assert 'guard:create_exists' in str(result)
    assert coding.peer.decisions == ['allow_once', 'cancelled']


def test_denied_out_of_scope_read_then_valid_edit(coding, caplog):
    from test_acp_scope import dispatch

    coding.peer.outside = 'private-missing.txt'
    result = dispatch(coding)
    assert result['kanban_outcome'] == 'review', result.get('error')
    assert coding.peer.denied == ['reject_once-read'] and coding.peer.decisions == ['allow_once']
    assert '+return_value = 17' in result['summary'] and 'private-missing' not in result['summary']
    warnings = [json.loads(r.getMessage()) for r in caplog.records if r.name == 'hermes_teammates.acp_scope']
    warning, = [w for w in warnings if w['event'] == 'guard_out_of_scope']
    assert warning == {'event': 'guard_out_of_scope', 'kind': 'read', 'category': 'unstaged_in_workspace',
                       'status': 'pending', 'single_frame': False, 'staged_count': 2,
                       'has_read_paths': True, 'retryable': True}
    assert 'private-missing' not in caplog.text and coding.peer.stage.name not in caplog.text
    assert not (coding.peer.stage / 'private-missing.txt').exists()
