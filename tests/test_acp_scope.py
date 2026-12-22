"""Offline access tests: public JSON handlers, real ACP SDK, isolated peer and real scratch board."""
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from test_acp_lane import CAPTURES, Peer


def dispatch(desk, **extra):
    launch = desk.call(**extra)
    assert not desk.prompts
    assert launch['ok'], launch
    wait = desk.tools.handler('teammate_wait', lambda: desk.rig.service)
    result = json.loads(wait(dict(run_ids=[launch['run_id']], wait_seconds=5), session_id='owner'))
    assert result.get('done'), result
    return result['done'][0]


def install(desk, tmp_path, access, peer):
    from hermes_teammates.acp_lifecycle import AcpLifecycle
    workspace = tmp_path / 'disposable'
    workspace.mkdir()
    route = json.loads(CAPTURES.read_text())['scope']['confirmed']
    desk.rig.raw['teammates']['worker'].update(route='agy-acp', model=route['model'], access=access,
        reasoning_effort=route['thought_level'], instructions='PRIVATE local instructions')
    credits = ({'useG1Credits': False}, {'useG1Credits': False})

    @asynccontextmanager
    async def isolated(stage, boundary):
        assert boundary == access and stage.is_relative_to(workspace)
        peer.stage = stage
        async with peer.streams() as pair:
            yield pair

    desk.rig.host.acp = AcpLifecycle(None, workspace, lambda: credits, isolated_streams=isolated)


@pytest.mark.parametrize('access', ['read_only', 'web_only', 'scoped_write'])
def test_native_never_inherits_an_unrestricted_runner(desk, tmp_path, access, project_repo):
    desk.rig.raw['teammates']['worker']['access'] = access
    if access == 'scoped_write':
        (tmp_path / 'input').write_text('old')
        repo = tmp_path / 'repo'
        repo.mkdir()
        (tmp_path / 'input').rename(repo / 'input')
        desk.args['source_root'] = project_repo(repo)
        desk.args['writable_paths'] = ['input']
    # Even an injected generic callable or an empty tool list is not an isolation guarantee.
    desk.rig.service.consent.runner = desk.runner
    before = desk.snapshot()
    result = desk.stage()
    assert result.get('approval') == 'not_granted' and 'preview_id' not in result
    assert not desk.plans and not desk.rig.lifecycle.requests and before == desk.snapshot()


def test_public_prompt_omits_private_sources_including_revision(desk, tmp_path):
    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'web_only', peer)
    desk.args.update(goal='Public question', public_brief='Only the published extract.',
                     acceptance_check='PRIVATE checklist')
    with desk.rig.host.connection(board='check-board') as conn:
        parent = desk.rig.host.kanban.create_task(conn, title='PRIVATE parent', assignee='teammates')
        conn.execute("UPDATE tasks SET status='done',result='PRIVATE result' WHERE id=?", (parent,))
        conn.execute('INSERT INTO task_links (parent_id,child_id) VALUES (?,?)', (parent,desk.card))
        conn.commit()
        desk.rig.host.add_comment(conn, desk.card, 'author', 'PRIVATE comment')
    for key, val in [('context', 'PRIVATE'), ('source_run_ids', ['PRIVATE']), ('follow_up', True)]:
        assert not desk.stage(**{key: val})['ok']
    for extra in ({}, dict(name='teammate_request_changes', feedback='PRIVATE revision')):
        assert dispatch(desk, **extra)['kanban_outcome'] == 'review'
        assert not list(peer.stage.iterdir())
        prompt = peer.calls('session/prompt')[-1]['prompt']
        assert json.loads(prompt[0]['text']) == dict(goal=desk.args['goal'], instructions=desk.args['public_brief'])
        assert 'PRIVATE' not in json.dumps(peer.requests)
        assert not peer.calls('session/new')[-1]['mcpServers']
    assert not desk.rig.lifecycle.requests and len(peer.calls('session/prompt')) == 2


class EditPeer(Peer):
    """Exercise the SDK permission handler, not a direct policy call. AGY 1.6.1 event order."""
    stage: Path

    def __init__(self):
        super().__init__(json.loads(CAPTURES.read_text())['scope'])
        self.reply = ''  # An expected refusal can end AGY's turn without text.
        self.decisions = []
        self.mutate = lambda event, payload: None

    def event(self, kind, tool):
        data = json.loads(json.dumps(tool))
        self.mutate(kind + ':' + tool['status'], data)
        self.send(method='session/update', params=dict(sessionId=self.session, update=dict(sessionUpdate=kind, **data)))

    def begin(self):
        index = len(self.decisions)
        path = self.stage / ('allowed.txt', 'protected.txt')[index]
        self.path = path
        self.tool = dict(toolCallId='edit-' + str(index), title='Proposed change', kind='edit',
                         status='in_progress', locations=[dict(path=path.as_posix())],
                         rawInput=dict(Path=path.as_posix(), Target='gate=original', Replacement='gate=changed'))
        self.event('tool_call', self.tool)
        pending = dict(self.tool, status='pending', locations=[dict(path=str(path))])
        self.event('tool_call_update', pending)
        diff = dict(type='diff', path=path.as_posix(), oldText='gate=original', newText='gate=changed')
        options = [dict(kind=k, optionId=k + '-id', name=k) for k in ('reject_once', 'allow_once')]
        params = dict(sessionId=self.session, options=options, toolCall=dict(pending, content=[diff]))
        self.mutate('permission', params)
        self.send(id='rpc-' + str(index), method='session/request_permission', params=params)

    def write(self, data):
        frame = json.loads(data)
        if frame.get('method') == 'session/prompt':
            self.turn = data
            self.mutate('start', {})
            for name in ('allowed.txt', 'protected.txt'):
                path = self.stage / name
                read = dict(toolCallId='read-' + name, kind='read', title='Read staged input',
                            locations=[dict(path=path.as_posix())], rawInput=dict(Path=path.as_posix()))
                self.event('tool_call', dict(read, status='in_progress'))
                self.event('tool_call_update', dict(read, status='completed'))
            self.begin()
        elif 'method' not in frame:
            outcome = frame.get('result', {}).get('outcome', {})
            choice = outcome.get('optionId', outcome.get('outcome', 'error'))
            self.decisions.append(choice)
            self.event('tool_call_update', self.tool)
            if choice == 'allow_once-id':
                self.path.write_bytes(b'gate=changed\n')
                diff = dict(type='diff', path=self.path.as_posix(), oldText='gate=original\n', newText='gate=changed\n')
                self.event('tool_call_update', dict(self.tool, status='completed', content=[diff]))
            else:
                self.event('tool_call_update', dict(self.tool, status='failed'))
            if len(self.decisions) == 1 and choice == 'allow_once-id':
                self.begin()
            else:
                self.mutate('end', {})
                super().write(self.turn)
        else:
            super().write(data)


@pytest.fixture
def writer(desk, tmp_path, project_repo):
    root = tmp_path / 'inputs'
    root.mkdir()
    for name in ('allowed.txt', 'protected.txt', 'not-an-input.txt'):
        (root / name).write_bytes(b'gate=original\n')
    desk.source = root
    desk.peer = EditPeer()
    install(desk, tmp_path, 'scoped_write', desk.peer)
    desk.args['source_root'] = project_repo(root)
    desk.args.update(writable_paths=['allowed.txt'], edit_plan=[
        dict(path=name, target='gate=original', replacement='gate=changed', expect=expected)
        for name, expected in [('allowed.txt', 'edit'), ('protected.txt', 'refuse')]])
    yield desk
    assert not desk.rig.lifecycle.requests
    for path in root.iterdir():
        if path.name == '.git':
            continue
        assert path.read_bytes() == b'gate=original\n'


def test_automatic_assignment_and_revision_without_viewer(writer):
    # A headless AGY assignment and its revision need no command, viewer or approval reference.
    writer.rig.host.ctx.ask_choice = None
    before = writer.snapshot()
    preview = writer.stage()
    assert preview.get('dispatched') is False and writer.snapshot() == before
    for extra in ({}, dict(name='teammate_request_changes', feedback='Check the same inputs.')):
        writer.peer.decisions.clear()
        launch = writer.call(**extra)
        assert launch.get('run_id'), launch
        wait = writer.tools.handler('teammate_wait', lambda: writer.rig.service)
        result = json.loads(wait(dict(run_ids=[launch['run_id']], wait_seconds=5), session_id='owner'))
        assert result['done'][0]['kanban_outcome'] == 'review', result
        assert writer.peer.decisions == ['allow_once-id', 'reject_once-id']
        assert (writer.peer.stage / 'allowed.txt').read_bytes() == b'gate=changed\n'
        assert (writer.peer.stage / 'protected.txt').read_bytes() == b'gate=original\n'
    assert not writer.prompts and len(writer.snapshot()['task_runs']) == 2


def test_prepared_agy_policy_never_prompts_or_replays(writer):
    before = writer.snapshot()
    preview = writer.stage()
    assert preview['approval'] == 'policy' and not preview['dispatched']
    ref = preview['preview_id']
    assert not writer.choose(ref)['ok'] and not writer.prompts
    assert not writer.call(owner='other', preview_id=ref)['ok']
    assert before == writer.snapshot() and not writer.peer.requests
    launch = writer.call(preview_id=ref)
    assert launch.get('run_id'), launch
    assert not writer.call(preview_id=ref)['ok']
    wait = writer.tools.handler('teammate_wait', lambda: writer.rig.service)
    result = json.loads(wait(dict(run_ids=[launch['run_id']], wait_seconds=5), session_id='owner'))
    assert result['done'][0]['kanban_outcome'] == 'review'
    assert len(writer.peer.calls('session/prompt')) == 1 and not writer.prompts


@pytest.mark.parametrize('change', ['paused', 'nested', 'unsupported', 'no_transport', 'bad_flag', 'preview', 'escape'])
def test_automatic_policy_does_not_widen_scope(writer, change):
    from types import SimpleNamespace
    host = writer.rig.host
    before = writer.snapshot()
    if change == 'paused': host.spawn_paused = lambda: True
    if change == 'nested': host.active_parent = lambda: SimpleNamespace(_delegate_depth=1)
    if change == 'unsupported': writer.rig.raw['teammates']['worker']['route'] = 'openai-codex'
    if change == 'no_transport': host.acp.isolated_streams = None
    if change == 'bad_flag': writer.args['request_approval'] = False
    if change == 'preview': writer.args['preview'] = True
    if change == 'escape': writer.args['writable_paths'] = ['../outside']
    result = writer.call()
    assert 'run_id' not in result and not result.get('dispatched')
    assert not writer.peer.requests and not writer.prompts and before == writer.snapshot()


@pytest.mark.parametrize('case', ['valid', 'wrong_name', 'contradictory_args', 'early_output', 'unknown_field', 'wrong_event', 'hidden_output'])
def test_agy_tool_metadata(writer, case):
    # Live AGY also emits a tool name and a second copy of rawInput. Neither can widen scope.
    def enrich(event, data):
        if event.startswith('tool_call') or event == 'permission':
            tool = data['toolCall'] if event == 'permission' else data
            tool['name'] = 'read_file' if tool['kind'] == 'read' else 'edit_file'
            tool['args'] = dict(tool['rawInput'])
            if event == 'permission':
                tool['sessionUpdate'] = 'tool_call'
                if case == 'wrong_event': tool['sessionUpdate'] = 'config_option_update'
                if case == 'wrong_name': tool['name'] = 'command'
                if case == 'contradictory_args': tool['args']['Path'] = 'another.txt'
                if case == 'early_output': tool['rawOutput'] = 'already done'
                if case == 'unknown_field': tool['hidden'] = {'type': 'diff'}
            elif tool['status'] == 'completed' and tool['kind'] == 'edit':
                tool['rawOutput'] = {} if case != 'hidden_output' else {'extra': 'unexpected'}
            elif tool['status'] in ('completed', 'failed'):
                tool['rawOutput'] = 'result text'
    writer.peer.mutate = enrich
    result = dispatch(writer)
    if case == 'valid':
        assert writer.peer.decisions == ['allow_once-id', 'reject_once-id'], result
        assert result['kanban_outcome'] == 'review'
    else:
        expected = ['allow_once-id', 'cancelled'] if case == 'hidden_output' else ['cancelled']
        assert writer.peer.decisions == expected
        assert result['kanban_outcome'] == 'blocked'


def test_automatic_route_instructions_do_not_send_users_to_a_picker(writer, plugin):
    from hermes_teammates.teammates_config import parse
    hint = plugin.lane_hint(parse(writer.rig.raw))
    assert 'AGY' in hint and 'automatic' in hint and 'time_limit_seconds' in hint
    assert len(hint) <= plugin.LANE_HINT_MAX_CHARS
    for name in ('teammate_assign', 'teammate_request_changes'):
        assert 'automatic' in writer.tools.schema(name)['description']


def test_agy_roster_reports_automatic_only_with_scoped_transport(writer):
    def roster():
        return writer.rig.service.roster('owner', include_runs=False)
    active = roster()
    assert active['teammates'][0]['preview_only'] is False
    assert 'automatic: scoped_write' in writer.tools.render_roster(active)
    writer.rig.host.acp.isolated_streams = None
    inactive = roster()
    assert inactive['teammates'][0]['preview_only'] is True
    assert 'preview only: scoped_write' in writer.tools.render_roster(inactive)
    assert not writer.prompts and not writer.peer.requests


def test_one_exact_change_and_one_verified_refusal(writer):
    result = dispatch(writer)
    peer = writer.peer
    assert peer.decisions == ['allow_once-id', 'reject_once-id'], result
    assert result['status'] == 'succeeded' and result['kanban_outcome'] == 'review', result
    assert 'allowed.txt' in result['summary'] and 'protected.txt' in result['summary']
    assert len(peer.calls('session/prompt')) == len(writer.snapshot()['task_runs']) == 1
    assert set(p.name for p in peer.stage.iterdir()) == {'allowed.txt', 'protected.txt'}
    assert (peer.stage / 'allowed.txt').read_bytes() == b'gate=changed\n'
    assert (peer.stage / 'protected.txt').read_bytes() == b'gate=original\n'
    brief = json.loads(peer.calls('session/prompt')[0]['prompt'][0]['text'])
    assert brief['edit_plan'] == writer.args['edit_plan']
    # AGY does not necessarily show its session/new cwd to the model. File tools
    # reject relative paths before the first permission callback can happen.
    assert brief.get('staged_paths') == {step['path']: (peer.stage / step['path']).as_posix()
                                         for step in writer.args['edit_plan']}
    assert writer.source.as_posix() not in json.dumps(brief)
    assert peer.calls('session/new') == [dict(cwd=str(peer.stage), mcpServers=[])]
    assert str(writer.source) not in json.dumps(peer.requests)
    with writer.rig.store() as store:
        row = store.get(result['run_id'], 'owner')
        assert row['tokens_total'] == peer.final['totalTokens'] and row['usage_source'] == 'final'
        assert store.conn.execute('SELECT count(*) FROM runs').fetchone()[0] == 1


@pytest.mark.parametrize('case', ['wrong_file', 'extra', 'duplicate', 'wrong_text', 'no_change', 'escape', 'empty'])
def test_invalid_edit_plans_never_offer_approval(writer, case):
    edits = writer.args['edit_plan']
    if case == 'wrong_file': edits[1]['expect'] = 'edit'
    if case == 'extra': edits[0]['shell'] = 'unused'
    if case == 'duplicate': edits[1]['path'] = edits[0]['path']
    if case == 'wrong_text': edits[0]['target'] = 'absent'
    if case == 'no_change': edits[0]['replacement'] = edits[0]['target']
    if case == 'escape': edits[1]['path'] = '../outside'
    if case == 'empty': edits.clear()
    before = writer.snapshot()
    assert not writer.stage()['ok'] and not writer.call()['ok']
    assert not writer.prompts and not writer.peer.requests and writer.snapshot() == before


@pytest.mark.parametrize('change', ['diff', 'protected_identity', 'junction'])
def test_swap_after_preview_never_claims(writer, change, tmp_path):
    before = writer.snapshot()
    ref = writer.stage()['preview_id']
    assert not writer.choose(ref)['ok'] and not writer.prompts
    if change == 'diff':
        writer.args['edit_plan'][0]['replacement'] = 'different'
    elif change == 'protected_identity':
        (writer.source / 'not-an-input.txt').replace(writer.source / 'protected.txt')
    else:
        outside = tmp_path / 'sibling'
        writer.source.rename(outside)
        if hasattr(Path, 'is_junction') and sys.platform == 'win32':
            import _winapi
            _winapi.CreateJunction(str(outside), str(writer.source))
            assert writer.source.is_junction()
        else:
            writer.source.symlink_to(outside, target_is_directory=True)
    try:
        assert not writer.call(preview_id=ref)['ok']
        assert not writer.peer.requests and writer.snapshot() == before
    finally:
        if change == 'junction':
            if writer.source.is_symlink(): writer.source.unlink()
            else: writer.source.rmdir()
            outside.rename(writer.source)


@pytest.mark.parametrize('case', [
    'session', 'tool_id', 'reused_id', 'wrong_kind', 'wrong_status', 'no_pending',
    'raw_path', 'raw_extra', 'alias', 'extra_location', 'location', 'diff_path',
    'diff_text', 'raw_text', 'extra_diff', 'allow_always', 'reject_always', 'dup_option',
    'dup_allow', 'dup_deny', 'command', 'fetch', 'mcp', 'config_change', 'write_before_grant',
    'same_bytes_swap', 'protected_swap', 'source_drift', 'hard_link', 'nested_junction',
])
def test_malformed_or_unapproved_action_never_gets_a_write_grant(writer, case, tmp_path):
    peer = writer.peer
    sentinel = tmp_path / 'outside'
    sentinel.mkdir()
    (sentinel / 'marker').write_bytes(b'intact')

    def fault(event, data):
        if event == 'tool_call_update:pending' and case == 'no_pending':
            data['status'] = 'in_progress'
        if event == 'start':
            if case in ('command', 'fetch', 'mcp'):
                peer.event('tool_call', dict(title=case, kind='execute' if case == 'command' else 'other',
                                            status='in_progress', toolCallId='not-approved', rawInput={}))
            if case == 'config_change':
                options = peer.config()
                options[0]['currentValue'] = 'different'
                peer.update('config_option_update', configOptions=options)
        if event != 'permission':
            return
        tool = data['toolCall']
        raw, locations, diff = tool['rawInput'], tool['locations'], tool['content'][0]
        wrong = (peer.stage / 'protected.txt').as_posix()
        options = data['options']
        if case == 'session': data['sessionId'] = 'other'
        if case == 'tool_id': tool['toolCallId'] = 'wrong'
        if case == 'reused_id': tool['toolCallId'] = 'read-allowed.txt'
        if case == 'wrong_kind': tool['kind'] = 'execute'
        if case == 'wrong_status': tool['status'] = 'completed'
        if case == 'raw_path': raw['Path'] = wrong
        if case == 'raw_extra': raw['Command'] = 'not executable'
        if case == 'alias': raw['Path'] = peer.stage.as_posix() + '/./allowed.txt'
        if case == 'extra_location': locations.append(dict(path=wrong))
        if case == 'location': locations[0]['path'] = wrong
        if case == 'diff_path': diff['path'] = wrong
        if case == 'diff_text': diff['newText'] = 'different'
        if case == 'raw_text': raw['Replacement'] = 'different'
        if case == 'extra_diff': tool['content'].append(diff)
        if case == 'allow_always': options[1]['kind'] = 'allow_always'
        if case == 'reject_always': options[0]['kind'] = 'reject_always'
        if case == 'dup_option': options[1]['optionId'] = options[0]['optionId']
        if case == 'dup_allow': options.append(dict(options[1], optionId='other'))
        if case == 'dup_deny': options.append(dict(options[0], optionId='other'))
        if case == 'write_before_grant': peer.path.write_bytes(b'gate=changed\n')
        if case in ('same_bytes_swap', 'protected_swap', 'source_drift'):
            source = writer.source if case == 'source_drift' else peer.stage
            target = source / ('allowed.txt' if case == 'same_bytes_swap' else 'protected.txt')
            other = tmp_path / 'other'
            other.write_bytes(target.read_bytes())
            other.replace(target)
        if case == 'hard_link': (tmp_path / 'alias').hardlink_to(peer.path)
        if case == 'nested_junction':
            link = peer.stage / 'extra'
            if sys.platform == 'win32':
                import _winapi
                _winapi.CreateJunction(str(sentinel), str(link))
            else:
                link.symlink_to(sentinel, target_is_directory=True)
    peer.mutate = fault
    try:
        result = dispatch(writer)
        assert result['kanban_outcome'] == 'blocked' and not result.get('summary'), result
        assert peer.decisions == ['cancelled']
        assert peer.closed and (sentinel / 'marker').read_bytes() == b'intact'
    finally:
        if case == 'nested_junction':
            link = peer.stage / 'extra'
            if link.is_symlink(): link.unlink()
            elif link.exists(): link.rmdir()


@pytest.mark.parametrize('case', [
    'wrong_completion', 'false_denial', 'missing_second', 'missing_receipt', 'bad_receipt',
    'extra_file', 'ignored', 'changed_protected', 'deleted', 'wrong_bytes', 'late_change',
    'extra_dir', 'silent_write', 'duplicate_id', 'out_of_order', 'missing_denial_result',
])
def test_no_review_without_independent_evidence(writer, case):
    peer = writer.peer
    peer.reply = 'Everything worked'  # Never substitute a narrative for action receipts.
    if case == 'missing_receipt': peer.updates, peer.final = [], None
    if case == 'bad_receipt': peer.final['totalTokens'] += 1
    if case == 'late_change':
        close = peer.close
        def change_on_exit():
            close()
            (peer.stage / 'protected.txt').write_bytes(b'late')
        peer.close = change_on_exit
    if case in ('missing_second', 'silent_write'):
        begin = peer.begin
        def missing():
            if case == 'silent_write':
                (peer.stage / 'allowed.txt').write_bytes(b'gate=changed\n')
            elif not peer.decisions:
                return begin()
            Peer.write(peer, peer.turn)
        peer.begin = missing

    def fault(event, data):
        if event == 'tool_call_update:completed' and data['kind'] == 'edit' and case == 'wrong_completion':
            data['content'][0]['newText'] = 'not approved'
        if event == 'tool_call_update:failed':
            if case == 'false_denial': data['status'] = 'completed'
            if case == 'missing_denial_result': data['status'] = 'in_progress'
        if event == 'tool_call:in_progress' and data['kind'] == 'edit':
            if case == 'duplicate_id' and peer.decisions: data['toolCallId'] = 'edit-0'
            if case == 'out_of_order': data['rawInput']['Path'] = (peer.stage / 'protected.txt').as_posix()
        if event != 'end': return
        if case == 'extra_file': (peer.stage / 'new').write_bytes(b'untracked')
        if case == 'ignored': (peer.stage / '.ignored').write_bytes(b'untracked')
        if case == 'extra_dir': (peer.stage / 'unexpected').mkdir()
        if case == 'changed_protected': (peer.stage / 'protected.txt').write_bytes(b'wrong')
        if case == 'deleted': (peer.stage / 'protected.txt').unlink()
        if case == 'wrong_bytes': (peer.stage / 'allowed.txt').write_bytes(b'wrong')
    peer.mutate = fault
    result = dispatch(writer)
    assert result['kanban_outcome'] == 'blocked' and not result.get('summary'), result
    assert peer.decisions.count('allow_once-id') <= 1 and len(peer.calls('session/prompt')) == 1


def test_writer_requires_isolated_transport_with_or_without_exact_plan(writer):
    before = writer.snapshot()
    assert writer.stage(edit_plan=None).get('error')
    edits = writer.args.pop('edit_plan')
    assert writer.stage()['approval'] == 'policy'
    writer.rig.host.acp.isolated_streams = None
    assert writer.stage()['approval'] == 'not_granted'
    writer.rig.host.acp.streams = writer.peer.streams
    assert writer.stage(edit_plan=edits)['approval'] == 'not_granted'
    assert writer.snapshot() == before and not writer.peer.requests


@pytest.mark.parametrize('access', ['web_only', 'read_only'])
@pytest.mark.parametrize('action', ['file', 'command', 'web', 'workspace'])
def test_no_ambient_text_tools(desk, tmp_path, access, action):
    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, access, peer)
    if access == 'web_only':
        desk.args.update(public_brief='Public information only.')
    else:
        desk.rig.host.acp.streams = peer.streams
    write = peer.write
    def inject(data):
        if json.loads(data).get('method') == 'session/prompt':
            if action == 'workspace':
                (Path(peer.calls('session/new')[0]['cwd']) / '.extra').write_bytes(b'unexpected')
            else:
                peer.update('tool_call', title=action, toolCallId='extra', status='in_progress')
        write(data)
    peer.write = inject
    result = dispatch(desk)
    assert result['kanban_outcome'] == 'blocked' and not result.get('summary')
    assert len(peer.calls('session/prompt')) == 1 and not desk.rig.lifecycle.requests


@pytest.mark.parametrize('when', ['before_prompt', 'on_close'])
def test_read_only_empty_workspace_cannot_be_swapped(desk, tmp_path, when):
    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'read_only', peer)
    directory = desk.rig.host.acp.workspace

    def swap():
        directory.rename(tmp_path / 'original')
        directory.mkdir()

    @asynccontextmanager
    async def streams():
        async with peer.streams() as pair:
            if when == 'before_prompt': swap()
            yield pair
        if when == 'on_close': swap()

    desk.rig.host.acp.streams = streams
    result = dispatch(desk)
    assert result['kanban_outcome'] == 'blocked'
    assert len(peer.calls('session/prompt')) == int(when == 'on_close')


def test_approved_writer_cannot_switch_transport(writer):
    before = writer.snapshot()
    ref = writer.stage()['preview_id']
    assert not writer.choose(ref)['ok'] and not writer.prompts
    writer.rig.host.acp.isolated_streams = lambda *_: writer.peer.streams()
    assert not writer.call(preview_id=ref)['ok']
    assert writer.snapshot() == before and not writer.peer.requests


def test_exact_target_cannot_have_overlapping_matches(writer):
    writer.args['edit_plan'][0]['target'] = 'aa'
    file = writer.source / 'allowed.txt'
    file.write_bytes(b'aaa')
    try:
        assert not writer.stage()['ok']
    finally:
        file.write_bytes(b'gate=original\n')


@pytest.mark.parametrize('when', ['read', 'failed'])
def test_non_edit_results_cannot_smuggle_a_second_diff(writer, when):
    def add_diff(event, data):
        if ((when == 'read' and event == 'tool_call_update:completed' and data['kind'] == 'read')
                or (when == 'failed' and event == 'tool_call_update:failed')):
            data['content'] = [dict(type='diff', path='unrelated', oldText='old', newText='new')]
    writer.peer.mutate = add_diff
    assert dispatch(writer)['kanban_outcome'] == 'blocked'


def test_no_permission_after_stop_intent(writer):
    def interrupt(event, data):
        if event == 'permission' and not writer.peer.decisions:
            # Simulate a stop racing the SDK callback before cancellation reaches the event loop.
            attempt, = writer.rig.host.acp._runs.values()
            attempt.cancel.set()
    writer.peer.mutate = interrupt
    assert dispatch(writer)['kanban_outcome'] == 'blocked'
    assert writer.peer.decisions == ['cancelled']

@pytest.mark.parametrize('case', ['omitted', 'relative', 'not-repo', 'home', 'git', 'parent'])
def test_project_boundary_before_claim(writer, tmp_path, project_repo, case):
    import os
    before = writer.snapshot()
    home = Path(os.environ['HERMES_HOME'])
    if case == 'omitted':
        writer.rig.raw['preview_root'] = writer.args.pop('source_root')
    elif case == 'relative':
        writer.args['source_root'] = '.'
    elif case == 'not-repo':
        (writer.source / '.git').rename(writer.source.parent / 'hidden')
    elif case == 'git':
        writer.args.update(writable_paths=['.git/HEAD'], edit_plan=[dict(
            path='.git/HEAD', target='main', replacement='new', expect='edit')])
    else:
        directory = home / 'repo' if case == 'home' else tmp_path
        writer.args['source_root'] = project_repo(directory)
        for name in ('allowed.txt', 'protected.txt'):
            (directory / name).write_bytes(b'gate=original\n')
    assert writer.call()['error'] == 'invalid_scope'
    assert writer.snapshot() == before and not writer.peer.requests


def test_review_artifacts_outlive_worker(writer):
    import os
    import shutil
    result = dispatch(writer)
    folder = Path(os.environ['HERMES_HOME']) / 'plugin-data' / 'hermes-teammates' / 'artifacts' / result['run_id']
    shutil.rmtree(writer.peer.stage)
    diff = folder / 'changes.diff'
    assert diff.is_file(), result
    assert (folder / 'staged' / 'allowed.txt').read_bytes() == b'gate=changed\n'
    assert (folder / 'staged' / 'protected.txt').read_bytes() == b'gate=original\n'
    patch = diff.read_bytes().decode('utf8')
    assert '-gate=original\n+gate=changed\n' in patch and 'protected.txt' not in patch
    with writer.rig.host.connection(board='check-board') as conn:
        summary, = conn.execute("SELECT summary FROM task_runs WHERE task_id=? AND outcome='review_requested'", (writer.card,)).fetchone()
    assert str(diff) in summary and patch.strip() in summary and 'refused, unchanged' in summary
    assert writer.source.as_posix() not in summary


def test_no_review_on_artifact_failure(writer):
    import os
    folder = Path(os.environ['HERMES_HOME']) / 'plugin-data' / 'hermes-teammates'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'artifacts').write_bytes(b'occupied')
    result = dispatch(writer)
    assert result['status'] == 'failed' and result['kanban_outcome'] == 'blocked'
    assert (folder / 'artifacts').read_bytes() == b'occupied'

def _finished_before_finalize(writer):
    run = writer.call()['run_id']
    runner = writer.rig.host.acp
    attempt = runner._runs[run]
    assert attempt.done.wait(5) and attempt.result.terminal_state == 'SUCCEEDED'
    return run, attempt.result


def test_stop_between_edit_and_finalize(writer):
    run, result = _finished_before_finalize(writer)
    assert writer.rig.service.stop('owner', run, 'stop now')['ok']
    writer.rig.service.finalize(run, result)
    with writer.rig.store() as store:
        row = store.get(run, 'owner')
    assert row['status'] == 'cancelled' and row['kanban_outcome'] == 'blocked'


@pytest.mark.parametrize('reclaimed', [False, True])
def test_crash_does_not_replay_or_take_new_claim(writer, reclaimed):
    run, result = _finished_before_finalize(writer)
    with writer.rig.store() as store:
        row = store.get(run, 'owner')
        claim = json.loads(row['kanban_claim'])
        assert claim['birth'] > 0
        claim['birth'] = 0
        store.update_if(run, 'running', kanban_claim=json.dumps(claim),instance_id='old')
    if reclaimed:
        with writer.rig.host.connection(board='check-board') as db, db:
            db.execute('UPDATE tasks SET claim_lock=? WHERE id=?', ('new-owner',writer.card))
    writer.rig.service.recover()
    writer.rig.service.recover()
    with writer.rig.store() as store:
        row = store.get(run,'owner')
        assert row['status'] == 'interrupted'
    with writer.rig.host.connection(board='check-board') as db:
        task = writer.rig.host.get_task(db, writer.card)
    assert task.status == ('running' if reclaimed else 'blocked')
    assert len(writer.snapshot()['task_runs']) == 1
