"""Cross-process continuity via registered handlers, real ACP SDK and in-memory wire peers."""
import hashlib
import json
import shutil
import sqlite3
from contextlib import closing

import pytest
from test_acp_freeform import Reader
from test_acp_lane import CAPTURES, Peer
from test_acp_scope import EditPeer, dispatch, install

REVISION = dict(name='teammate_request_changes', feedback='Check again.')


def row(desk, run):
    with desk.rig.service.store_factory() as store:
        return store.get(run['run_id'], 'owner')


def card(desk):
    with desk.rig.host.connection(board='check-board') as conn:
        return desk.rig.host.kanban.create_task(conn, title='Other', assignee='teammates')


def attach(desk, tmp_path, peer_type=Reader, **options):
    peer = peer_type(json.loads(CAPTURES.read_text())['scope'])
    for key, value in options.items():
        setattr(peer, key, value)
    work = tmp_path / ('worker-' + str(len(list(tmp_path.glob('worker-*')))))
    work.mkdir()
    install(desk, work, 'read_only', peer)
    return peer


@pytest.fixture
def reader(desk, tmp_path, project_repo):
    root = tmp_path / 'src'
    root.mkdir()
    (root / 'rules.txt').write_bytes(b'sensitive fixture')
    desk.args.update(source_root=project_repo(root), read_paths=['rules.txt'])
    desk.peer = attach(desk, tmp_path)
    desk.source = root
    return desk


def test_v6_migration_twice(tmp_path, plugin):
    from hermes_teammates.teammates_store import MIGRATIONS, SCHEMA, Store
    added = {'acp_session_id', 'scope_files_json', 'scope_digest', 'session_mode', 'parent_run_id'}
    path = tmp_path / 'v5.db'
    with closing(sqlite3.connect(path)) as con, con:
        con.executescript(SCHEMA + "UPDATE meta SET value='5' WHERE key='schema_version';")
        for name, kind in MIGRATIONS.items():
            if name not in added:
                con.execute(f'ALTER TABLE runs ADD COLUMN {name} {kind}')
        con.execute("INSERT INTO runs(run_id, teammate, owner_session_id, goal, status, instance_id, pid, created_at) "
                    "VALUES ('legacy','agent','owner','old','succeeded','host',1,42)")
    for current in (path, tmp_path / 'v6.db'):
        # A copy bypasses the process-local initialized-path cache.
        if current != path:
            shutil.copyfile(path, current)
        with Store(sqlite3.connect(current)) as store:
            assert store.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == '6'
            old = store.get('legacy', 'owner')
            assert all(old[name] is None for name in added)


def test_private_receipt_and_scope_hash(reader):
    result = dispatch(reader)
    assert result['kanban_outcome'] == 'review'
    record = row(reader, result)
    assert record.get('acp_session_id') == reader.peer.session
    assert result['session_mode'] == 'fresh' and result['parent_run_id'] is None
    assert 'acp_session_id' not in result and 'scope_files_json' not in result and reader.peer.session not in str(result)
    raw = record['scope_files_json']
    assert 'sensitive fixture' not in raw and str(reader.source) not in raw
    assert json.loads(raw)['files'] == {'rules.txt': hashlib.sha256(b'sensitive fixture').hexdigest()}
    assert len(record['scope_digest']) == 64


def test_failed_turn_has_no_session(reader):
    reader.peer.violation = 'mutation'
    result = dispatch(reader)
    assert result['kanban_outcome'] == 'blocked'
    assert row(reader, result)['acp_session_id'] is None


def test_stop_adjudication_discards_successful_session(reader):
    launch = reader.call()
    service = reader.rig.service
    with service.store_factory() as store:
        store.update(launch['run_id'], stop_requested_at=service.clock(), stop_reason='cancelled by owner')
    wait = reader.tools.handler('teammate_wait', lambda: service)
    result = json.loads(wait(dict(run_ids=[launch['run_id']], wait_seconds=5), session_id='owner'))
    assert result['done'][0]['status'] == 'cancelled'
    assert row(reader, launch)['acp_session_id'] is None


def brief(peer):
    return json.loads(peer.calls('session/prompt')[-1]['prompt'][0]['text'])


def test_warm_revision_forks_unchanged_inputs(reader, tmp_path):
    first = dispatch(reader)
    previous = row(reader, first)
    second_peer = attach(reader, tmp_path)
    preview = reader.stage(**REVISION)
    assert reader.peer.session not in str(preview)
    result = dispatch(reader, **REVISION)
    assert second_peer.calls('session/fork') == [dict(sessionId=reader.peer.session,
        cwd=str(second_peer.stage), mcpServers=[])]
    assert not second_peer.calls('session/new') and reader.peer.stage != second_peer.stage
    assert result['session_mode'] == 'forked' and result['parent_run_id'] == first['run_id']
    assert result['kanban_outcome'] == 'review' and row(reader, result)['acp_session_id'] == second_peer.session
    assert second_peer.session != reader.peer.session and row(reader, first) == previous
    assert row(reader, first)['scope_digest'] == row(reader, result)['scope_digest']
    sent = brief(second_peer)
    assert sent['changed_since_parent'] == [] and 'ignore earlier temp paths' in str(sent)
    assert sent['staged_paths']['rules.txt'] == (second_peer.stage / 'rules.txt').as_posix()
    assert [c['configId'] for c in second_peer.calls('session/set_config_option')][:2] == ['model', 'thought_level']
    assert result['tokens_cache_read'] == second_peer.final['cachedReadTokens']


@pytest.mark.parametrize('change', ['unchanged', 'modified', 'added', 'fresh', 'fallback', 'mutation'])
def test_no_read_guard(reader, tmp_path, change):
    dispatch(reader)
    peer = attach(reader, tmp_path, Reader if change == 'mutation' else Peer)
    if change == 'modified':
        (reader.source / 'rules.txt').write_bytes(b'different')
    if change == 'added':
        (reader.source / 'new.txt').write_bytes(b'new')
        reader.args['read_paths'].append('new.txt')
    if change == 'fallback':
        peer.rpc_error = dict(code=-32002, message='Resource not found')
    if change == 'mutation':
        send = peer.write
        def mutate(data):
            if json.loads(data).get('method') == 'session/prompt':
                (peer.stage / 'rules.txt').write_text('corrupt')
            send(data)
        peer.write = mutate
    result = dispatch(reader, **REVISION, fresh_session=change == 'fresh')
    assert result['kanban_outcome'] == 'blocked'
    assert ('disk_mismatch' if change == 'mutation' else 'no_completed_read') in result['error']
    if change in ('modified', 'added'):
        assert brief(peer)['changed_since_parent'] == ['rules.txt' if change == 'modified' else 'new.txt']
    assert row(reader, result)['acp_session_id'] is None


@pytest.mark.parametrize('mismatch', ['model', 'effort', 'teammate', 'access', 'repo', 'board', 'corrupt', 'opt-out'])
def test_revision_requires_exact_match(reader, tmp_path, mismatch, project_repo):
    first = dispatch(reader)
    peer = attach(reader, tmp_path)
    if mismatch == 'repo':
        other = tmp_path / 'other'
        other.mkdir()
        (other / 'rules.txt').write_bytes(b'sensitive fixture')
        reader.args['source_root'] = project_repo(other)
    elif mismatch != 'opt-out':
        values = dict(model={'model': 'different'}, effort={'requested_effort': 'low'},
                      teammate={'teammate': 'different'}, board={'kanban_board': 'elsewhere'},
                      corrupt={'scope_files_json': '{'}, access={'scope_files_json': row(reader, first)[
                          'scope_files_json'].replace('read_only', 'scoped_write')})
        with reader.rig.service.store_factory() as store:
            store.update(first['run_id'], **values[mismatch])
    result = dispatch(reader, **REVISION, fresh_session=mismatch == 'opt-out')
    assert result['kanban_outcome'] == 'review' and result['session_mode'] == 'fresh'
    assert result['parent_run_id'] is None and not peer.calls('session/fork') and peer.calls('session/new')
    assert 'changed_since_parent' not in brief(peer)


@pytest.mark.parametrize('code,message', [(-32002, 'Resource not found'), (-32603, 'Failed to read session: corrupt')])
def test_missing_session_falls_back_before_prompt(reader, tmp_path, code, message):
    dispatch(reader)
    peer = attach(reader, tmp_path, rpc_error=dict(code=code, message=message), session='replacement')
    result = dispatch(reader, **REVISION)
    assert result['session_mode'] == 'fresh' and result['parent_run_id'] is None
    assert row(reader, result)['acp_session_id'] == 'replacement'
    assert [x['method'] for x in peer.requests][:3] == ['initialize', 'session/fork', 'session/new']
    assert len(peer.calls('session/prompt')) == 1 and 'changed_since_parent' not in brief(peer)


@pytest.mark.parametrize('role', ['tester', 'tester_backup', 'reviewer', 'reviewer_backup'])
def test_blind_revisions_start_fresh(reader, tmp_path, role):
    roles = reader.rig.raw['teammates']
    roles[role.removesuffix('_backup')] = dict(roles['worker'])
    roles[role] = dict(roles['worker'])
    reader.args['teammate'] = role
    dispatch(reader)
    peer = attach(reader, tmp_path)
    result = dispatch(reader, **REVISION)
    assert result['session_mode'] == 'fresh' and result['parent_run_id'] is None
    assert peer.calls('session/new') and not peer.calls('session/fork')


def test_automatic_fork_same_id_blocks_before_prompt(reader, tmp_path):
    first = dispatch(reader)
    previous = row(reader, first)
    peer = attach(reader, tmp_path, session=reader.peer.session)
    result = dispatch(reader, **REVISION)
    assert result['kanban_outcome'] == 'blocked' and 'invalid_fork' in result['error']
    assert not peer.calls('session/new') and not peer.calls('session/prompt')
    assert row(reader, result)['acp_session_id'] is None and row(reader, first) == previous


def test_no_fallback_on_auth_error(reader, tmp_path):
    dispatch(reader)
    peer = attach(reader, tmp_path, rpc_error=dict(code=-32000, message='Authentication required'))
    result = dispatch(reader, **REVISION)
    assert result['kanban_outcome'] == 'blocked' and not peer.calls('session/new') and not peer.calls('session/prompt')


def test_no_implicit_fresh_opt_out(reader):
    assert not reader.call(**REVISION, fresh_session='false')['ok']
    assert not reader.call(fresh_session=True)['ok'] and not reader.peer.requests


def fork_card(desk, first, name='developer_complex', **config):
    role = dict(desk.rig.raw['teammates']['worker'])
    role.update(config)
    desk.rig.raw['teammates'][name] = role
    desk.args.update(kanban_task=card(desk), teammate=name, fork_from_run_id=first['run_id'])


@pytest.mark.parametrize('name', ['tester', 'tester_backup', 'reviewer', 'reviewer_backup'])
def test_blind_roles_refuse_even_with_matching_route(reader, name):
    first = dispatch(reader)
    fork_card(reader, first, name)
    before = reader.snapshot()
    assert reader.call()['error'] == 'invalid_fork'
    assert reader.stage()['error'] == 'invalid_fork'
    assert before == reader.snapshot() and len(reader.peer.calls('session/prompt')) == 1


@pytest.mark.parametrize('case', ['web_only', 'public_only', 'openai-codex', 'bifrost-local', 'board', 'model',
                                  'repo', 'failed', 'web_parent', 'no_sid', 'other_provider', 'empty', 'missing'])
def test_invalid_fork_never_claims(reader, tmp_path, project_repo, case):
    first = dispatch(reader)
    fork_card(reader, first)
    role = reader.rig.raw['teammates']['developer_complex']
    if case in ('web_only', 'public_only'):
        role['access'] = case
        if case == 'public_only':
            role.update(route='bifrost-free', model='free', automatic_public=True)
            del role['reasoning_effort']
    elif case in ('openai-codex', 'bifrost-local'):
        role.update(route=case, automatic_context=True)
        del role['reasoning_effort']
    elif case == 'model':
        role['model'] = 'gemini-4-neon'
    elif case == 'repo':
        other = tmp_path / 'other'
        other.mkdir()
        (other / 'rules.txt').write_bytes(b'sensitive fixture')
        reader.args['source_root'] = project_repo(other)
    elif case in ('missing', 'empty'):
        reader.args['fork_from_run_id'] = '' if case == 'empty' else 'tm_123456789abc'
    else:
        updates = {'board': dict(kanban_board='elsewhere'), 'failed': dict(status='failed'),
                   'no_sid': dict(acp_session_id=None), 'other_provider': dict(provider='openai-codex'),
                   'web_parent': dict(scope_files_json=row(reader, first)['scope_files_json'].replace('read_only', 'web_only'))}
        with reader.rig.service.store_factory() as store:
            store.update(first['run_id'], **updates[case])
    before = reader.snapshot()
    assert reader.call()['error'] == 'invalid_fork'
    assert before == reader.snapshot() and len(reader.peer.calls('session/prompt')) == 1


@pytest.mark.parametrize('failure', ['rpc', 'same_id', 'blank_id', 'no_read'])
def test_fork_failure_never_falls_back(reader, tmp_path, failure):
    first = dispatch(reader)
    fork_card(reader, first)
    peer = attach(reader, tmp_path, Peer, session={'same_id': reader.peer.session, 'blank_id': ' '}.get(failure, 'fork'))
    if failure == 'rpc':
        peer.rpc_error = dict(code=-32002, message='PRIVATE not found')
    result = dispatch(reader)
    assert result['kanban_outcome'] == 'blocked' and not peer.calls('session/new')
    assert not row(reader, result)['acp_session_id'] and 'PRIVATE' not in str(result)
    if failure == 'no_read':
        assert 'no_completed_read' in result['error']
    else:
        assert 'invalid_fork' in result['error'] and not peer.calls('session/prompt')


@pytest.mark.parametrize('explicit', [False, True])
def test_cross_chat_fork_on_same_board_and_repo(reader, tmp_path, explicit):
    first = dispatch(reader)
    parent = row(reader, first)
    if explicit:
        fork_card(reader, first)
    peer = attach(reader, tmp_path)
    launch = reader.call(owner='next-chat', **({} if explicit else REVISION))
    assert launch['ok'], launch
    wait = reader.tools.handler('teammate_wait', lambda: reader.rig.service)
    result, = json.loads(wait(dict(run_ids=[launch['run_id']], wait_seconds=5), session_id='next-chat'))['done']
    assert result['kanban_outcome'] == 'review'
    assert result['session_mode'] == 'forked' and result['parent_run_id'] == first['run_id']
    assert peer.calls('session/fork') == [dict(sessionId=reader.peer.session, cwd=str(peer.stage), mcpServers=[])]
    assert not peer.calls('session/new') and reader.peer.session != peer.session
    with reader.rig.store() as store:
        assert store.get(result['run_id'], 'next-chat')['acp_session_id'] == peer.session
    assert row(reader, first) == parent


@pytest.mark.parametrize('status', ['failed', 'cancelled'])
def test_revision_does_not_skip_newer_attempt(reader, tmp_path, status):
    first = dispatch(reader)
    # A tied completion timestamp must still respect insertion order.
    later = dict(row(reader, first), run_id='tm_123456789abc', owner_session_id='next-chat',
                 status=status, acp_session_id=None)
    with reader.rig.store() as store:
        store.insert(later)
    peer = attach(reader, tmp_path)
    result = dispatch(reader, **REVISION)
    assert result['session_mode'] == 'fresh' and result['parent_run_id'] is None
    assert not peer.calls('session/fork') and peer.calls('session/new')


def test_fork_read_to_write_with_fresh_workspace(reader, tmp_path):
    reader.rig.raw['teammates']['debugger'] = dict(reader.rig.raw['teammates']['worker'])
    reader.args.update(teammate='debugger')
    first = dispatch(reader)
    previous = row(reader, first)
    fork_card(reader, first, access='scoped_write')
    for name in ('allowed.txt', 'protected.txt'):
        (reader.source / name).write_bytes(b'gate=original\n')
    del reader.args['read_paths']
    reader.args.update(writable_paths=['allowed.txt'], edit_plan=[
        dict(path=name, target='gate=original', replacement='gate=changed', expect=action)
        for name, action in [('allowed.txt', 'edit'), ('protected.txt', 'refuse')]])
    peer = EditPeer()
    peer.session = 'distinct-child'
    work = tmp_path / 'child'
    work.mkdir()
    install(reader, work, 'scoped_write', peer)
    preview = reader.stage()
    assert preview.get('ok') and reader.peer.session not in str(preview)
    result = dispatch(reader)
    assert result['session_mode'] == 'forked' and result['parent_run_id'] == first['run_id']
    assert result['kanban_outcome'] == 'review' and row(reader, result)['acp_session_id'] == peer.session
    assert previous == row(reader, first)
    assert peer.calls('session/fork') == [dict(sessionId=reader.peer.session, cwd=str(peer.stage), mcpServers=[])]
    assert not peer.calls('session/new') and peer.decisions == ['allow_once-id', 'reject_once-id']
    assert brief(peer)['changed_since_parent'] == ['allowed.txt', 'protected.txt']
    assert [x['configId'] for x in peer.calls('session/set_config_option')][:2] == ['model', 'thought_level']
    assert 'ignore earlier temp paths' in str(brief(peer)) and reader.peer.session not in str(brief(peer))


def test_board_check_schema(reader):
    schema = reader.tools.schema('teammate_check')
    params = schema['parameters']
    assert params['properties']['board'] == reader.tools.SPECS['teammate_assign'][1]['board']
    assert params['required'] == ['run_id'] and 'across chats' in schema['description']


@pytest.mark.parametrize('finished', [True, False])
def test_board_check_across_chats(reader, finished):
    service = reader.rig.service
    check = reader.tools.handler('teammate_check', lambda: service)
    reader.rig.host.kanban.create_board('other-board')
    run = dispatch(reader) if finished else reader.call()
    rid = run['run_id']
    saved = row(reader, run)
    assert saved['status'] == ('succeeded' if finished else 'running')

    def inspect(**args):
        return json.loads(check(dict(run_id=rid, **args), session_id='another'))

    assert inspect()['error'] == 'unknown_run'
    assert inspect(board='other-board')['error'] == 'unknown_run'
    assert inspect(board='missing-board')['error'] == 'unknown_board'
    assert inspect(board='')['error'] == 'invalid_board'
    assert row(reader, run) == saved
    result = inspect(board=' Check-Board ', wait_seconds=5, offset=0)
    assert result['ok'] and result['status'] == 'succeeded' and result['kanban_outcome'] == 'review'
    assert result['result_page'] == result['summary'] and result['summary']
    assert not {'acp_session_id', 'scope_files_json', 'scope_digest', 'owner_session_id'} & result.keys()
    assert reader.peer.session not in str(result)
    assert service._owners[rid] == 'owner' and row(reader, run)['owner_session_id'] == 'owner'
    assert inspect()['error'] == service.wait('another', [rid])['error'] == 'unknown_run'
    assert service.stop('another', rid)['error'] == 'unknown_run'
    assert service.check('owner', rid, offset=0) == result
    if finished:
        assert row(reader, run) == saved


def test_board_check_revalidates_claim_before_reply(reader, monkeypatch):
    service = reader.rig.service
    rid = dispatch(reader)['run_id']

    def revoke(row):
        with reader.rig.store() as store:
            store.update(row['run_id'], kanban_claim='{}')

    monkeypatch.setattr(service, '_handoff', revoke)
    assert service.check('another', rid, board='check-board')['error'] == 'unknown_run'


def test_board_check_requires_supervised_mode_and_claim(reader):
    service = reader.rig.service
    run = dispatch(reader)
    rid = run['run_id']
    with reader.rig.store() as store:
        original = row(reader, run)
        assert store.get_for_board(rid, 'check-board') == original
        assert store.get_for_board(rid, 'other-board') is None
        for claim in (None, '{', '[]', 'null', '{}', '{"supervised":1}', '{"supervised":"true"}'):
            store.update(rid, kanban_claim=claim)
            assert store.get_for_board(rid, 'check-board') is None
            assert service.check('another', rid, board='check-board')['error'] == 'unknown_run'
        store.update(rid, kanban_claim=original['kanban_claim'])
    reader.rig.raw['teammates'] = {'worker': {}}
    assert service.check('another', rid, board='check-board')['error'] == 'unknown_run'
    assert service.check('owner', rid)['ok']
