"""Public JSON contract for the supervised, non-dispatching preview."""
import json
import os

import pytest


def test_recommend_from_ledger(rig, monkeypatch, tmp_path):
    import sqlite3
    from hermes_teammates.teammates_tools import handler

    monkeypatch.setenv('PROVIDER_ROUTER_LATEST_SNAPSHOT', str(tmp_path / 'missing'))
    rig.raw['teammates'] = {'researcher': dict(route='agy-acp', model='gemini-test',
                                              access='read_only', reasoning_effort='medium',
                                              capabilities=['debug'])}
    with rig.store() as store:
        for i, (status, tokens) in enumerate([('succeeded', 40000), ('succeeded', 60000),
                                              ('failed', 1), ('running', 9), ('succeeded', 0)]):
            store.insert(dict(run_id=str(i), teammate='researcher', owner_session_id='owner',
                              goal='private', status=status, instance_id='test', pid=1, created_at=i,
                              requested_route='agy-acp', model='gemini-test', tokens_total=tokens))
        allowed = {'teammate', 'requested_route', 'provider', 'model', 'status', 'tokens_total', 'created_at'}
        store.conn.set_authorizer(lambda action, table, column, *_: sqlite3.SQLITE_DENY
                                  if action == sqlite3.SQLITE_READ and column not in allowed else sqlite3.SQLITE_OK)
        assert store.role_metrics(since=1) == {('researcher', 'agy-acp', 'gemini-test'):
                                               dict(total=3, succeeded=2, median_tokens=60000)}
    call = handler('teammates_recommend', lambda: rig.service)
    response = call({'capability': 'debug'}, session_id='owner')
    assert 'private' not in response
    result = json.loads(response)
    assert result['ok'] and result['recommended']['quota_unknown']
    stats = result['recommended']['breakdown']
    assert stats['median_tokens'] == 50000 and stats['pass_rate'] == 7 / 9
    assert not rig.lifecycle.requests


def test_recommend_opt_in(rig):
    from hermes_teammates.teammates_tools import handler
    rig.raw['teammates'] = {'reviewer': dict(route='agy-acp', model='gemini-test', access='read_only')}
    call = handler('teammates_recommend', lambda: rig.service)
    for flag in (False, True):
        result = json.loads(call(dict(capability='review_blind', writer_model='gemini-test',
                                      allow_same_family_fallback=flag), session_id='owner'))
        assert result['same_family_fallback'] is flag and bool(result['ranked']) is flag
    assert not rig.lifecycle.requests


@pytest.mark.parametrize('args', [{'capability': 'other'}, {'payload_bytes': True}, {'file_count': -1},
                                  {'allow_same_family_fallback': 1}, {'allow_same_family_fallback': None},
                                  {'context_chars': 0.5}, {'top_k': 11}, {'reserve_floor_pct': float('nan')},
                                  {'writer_family': ''}, {'read_paths': ['private']}])
def test_recommend_invalid_args(rig, args):
    from hermes_teammates.teammates_tools import handler
    call = handler('teammates_recommend', lambda: rig.service)
    result = json.loads(call(dict({'capability': 'debug'}, **args), session_id='owner'))
    assert result['error'] == 'invalid_recommendation'
    assert not rig.lifecycle.requests


@pytest.mark.parametrize('tags', ['debug', ['debug', 'debug'], ['bogus'], [None], None])
def test_invalid_capability_list(rig, tags):
    from hermes_teammates.teammates_config import parse
    rig.raw['teammates']['worker']['capabilities'] = tags
    assert 'worker' in parse(rig.raw)['invalid_teammates']


@pytest.fixture
def preview(rig, tmp_path):
    from hermes_teammates.teammates_tools import handler
    rig.raw['teammates'] = {'worker': {'route': 'agy-acp', 'model': 'example-model',
                                       'access': 'read_only', 'reasoning_effort': 'medium'}}
    tool = handler('teammate_assign', lambda: rig.service)

    def call(**params):
        args = dict({'preview': True, 'teammate': 'worker', 'goal': 'Inspect the inputs.'}, **params)
        return json.loads(tool(args, session_id='owner'))

    yield call
    assert not rig.lifecycle.requests
    assert not (tmp_path / 'runs.db').exists()


@pytest.mark.parametrize('settings', [dict(lane='-'), dict(unknown=True),
                                      dict(_roster_file={'errors': ['missing roster']})])
def test_global_failure_blocks_every_role(rig, settings):
    from hermes_teammates.teammates_config import parse
    rig.raw.update(settings)
    config = parse(rig.raw)
    assert config['global_config_errors'] == config['config_errors']
    service = rig.service
    assert service.recommend(dict(capability='debug'))['error'] == 'config_error'
    for name in config['teammates']:
        assert service.assign('owner', name, 'blocked')['error'] == 'config_error'
        assert service.chain('owner', [dict(title='blocked', teammate=name)])['error'] == 'config_error'
    assert not rig.lifecycle.requests


def test_role_errors_are_local(preview, rig):
    from hermes_teammates.teammates_config import parse
    roles = rig.raw['teammates']
    roles['worker']['description'] = 'x' * 301
    roles['experimental_backup'] = dict(roles['worker'])
    roles['experimental'] = dict(roles['worker'], unknown_key=True)
    roles['broken'] = None
    config = parse(rig.raw)
    assert not config['global_config_errors'] and 'worker' not in config['invalid_teammates']
    assert any('description' in e for e in config['config_errors'])
    assert preview()['ok']
    for name in ('experimental', 'experimental_backup', 'broken'):
        expected = '; '.join(config['invalid_teammates'][name])
        assert preview(teammate=name)['message'] == expected
        assert rig.service.request_changes('owner', 't_card', 'fix', name)['message'] == expected
    rig.raw['lane'] = '-'
    assert preview()['error'] == 'config_error'


def test_preview_through_assignment_tool(preview, rig):
    from hermes_teammates.teammates_tools import schema
    result = preview(board='example', kanban_task='t_example')
    assert result['ok'], result
    assert result['preview_only'] is True and result['dispatched'] is False
    assert 'run_id' not in result
    assert result['access'] == 'read_only'
    assert (result['route'], result['model'], result['reasoning_effort']) == ('agy-acp', 'example-model', 'medium')
    assert result['board'] == 'example' and result['kanban_task'] == 't_example'
    assert result['goal'] == 'Inspect the inputs.'
    assert schema('teammate_assign')['parameters']['properties']['preview']['type'] == 'boolean'


@pytest.mark.parametrize('route,model,access', [
    (None, 'some-model', 'read_only'), ('unsupported', 'some-model', 'read_only'),
    ('agy-acp', None, 'web_only'), ('agy-acp', 'm', None), ('agy-acp', 'm', 'admin'),
    ('agy-acp', 'm', ['read_only']), ('agy-acp', ' m ', 'web_only'),
])
def test_bad_identity_fails_closed(preview, rig, route, model, access):
    rig.raw['teammates']['worker'] = dict(route=route, model=model, access=access)
    assert preview()['error'] == 'config_error'


def test_no_automatic_substitution(preview, rig):
    primary = rig.raw['teammates']['worker']
    backup = dict(primary, route='openai-codex', model='alternate')
    rig.raw['teammates']['worker_backup'] = backup
    assert preview()['variant'] == 'primary'
    result = preview(teammate='worker_backup')
    assert result['variant'] == 'backup' and result['role'] == 'worker'
    assert (result['route'], result['model']) == ('openai-codex', 'alternate')
    assert 'reasoning_effort' in result['unsupported']
    assert 'route' in result['unsupported']
    assert preview(teammate='missing')['error'] == 'unknown_teammate'
    backup['access'] = 'scoped_write'
    assert preview(teammate='worker_backup')['error'] == 'config_error'
    del rig.raw['teammates']['worker']
    assert preview(teammate='worker_backup')['error'] == 'config_error'


@pytest.mark.parametrize('overrides', [dict(goal=''), dict(board='orphan'), dict(preview='true'),
                                       dict(context='private'), dict(source_run_ids=['previous']),
                                       dict(follow_up=True), dict(toolsets=['terminal']), dict(route='changed')])
def test_no_ignored_or_implicit_inputs(preview, overrides):
    assert preview(**overrides)['error'] == 'invalid_preview'


def test_no_stock_dispatch_for_supervised_roles(preview, rig):
    rig.raw['teammates']['worker']['route'] = 'openai-codex'
    assert preview(preview=False)['error'] == 'preview_only'
    assert rig.service.assign('owner', 'worker', 'never run')['error'] == 'preview_only'
    steps = [{'title': 'never create', 'teammate': 'worker'}]
    assert rig.service.chain('owner', steps, start=True)['error'] == 'preview_only'
    rig.raw['teammates']['worker'] = {'route': 'agy-acp', 'model': 'm'}
    assert rig.service.assign('owner', 'worker', 'never run')['error'] == 'config_error'


@pytest.fixture
def writer(preview, rig, tmp_path):
    rig.raw['teammates']['worker']['access'] = 'scoped_write'
    root = tmp_path / 'project'
    (root / 'src').mkdir(parents=True)
    (root / 'src' / 'target.txt').write_text('before', encoding='utf-8')
    rig.raw['preview_root'] = str(root)
    return preview, root


def test_writer_preview_validates_but_never_edits(writer):
    from hermes_teammates.teammates_tools import schema
    preview, root = writer
    result = preview(writable_paths=[r'src\target.txt'])
    assert result['ok'], result
    assert result['writable_paths'] == ['src/target.txt']
    assert (root / 'src' / 'target.txt').read_bytes() == b'before'
    for name in ('teammate_assign', 'teammate_request_changes'):
        paths = schema(name)['parameters']['properties']['writable_paths']
        assert paths['type'] == 'array' and paths['items']['type'] == 'string'


@pytest.mark.parametrize('paths', [None, 'src/target.txt', [], [1], [''], ['src'], ['absent'], ['.'],
    ['../target.txt'], ['src/../src/target.txt'], ['/absolute'], [r'C:\temp\target.txt'], [r'\\host\share\x'],
    ['src/target.txt:stream'], ['src/*.txt'], ['src/target.txt.'], ['src/target.txt '], ['src/NUL.txt'],
    ['src/target.txt', 'SRC/target.txt'], ['src/target.txt', r'src\target.txt'], ['src//target.txt']])
def test_reject_bad_scopes(writer, paths):
    preview, _ = writer
    assert preview(writable_paths=paths)['error'] == 'invalid_scope'


def test_no_scope_from_free_text_or_untrusted_root(writer, rig):
    preview, root = writer
    assert preview(goal='writable_paths: src/target.txt')['error'] == 'invalid_scope'
    del rig.raw['preview_root']
    assert preview(writable_paths=['src/target.txt'])['error'] == 'invalid_scope'
    assert preview(preview_root=str(root), writable_paths=['src/target.txt'])['error'] == 'invalid_preview'


def test_reject_hard_link(writer):
    preview, root = writer
    os.link(root / 'src' / 'target.txt', root / 'copy.txt')
    assert preview(writable_paths=['copy.txt'])['error'] == 'invalid_scope'


@pytest.mark.parametrize('access', ['read_only', 'web_only'])
def test_non_writer_scope(preview, rig, access):
    rig.raw['teammates']['worker']['access'] = access
    assert preview(writable_paths=[])['writable_paths'] == []
    assert preview(writable_paths=['target.txt'])['error'] == 'invalid_scope'


@pytest.mark.parametrize('access', ['read_only', 'web_only', 'scoped_write'])
def test_broad_toolsets_never_bypass_policy(preview, rig, access):
    rig.raw['teammates']['worker'].update(access=access, toolsets=['file', 'terminal'])
    assert preview()['error'] == 'config_error'


def test_kanban_root_is_disposable(tmp_path):
    from pathlib import Path
    from hermes_cli.kanban_db import kanban_db_path
    assert Path(kanban_db_path()).resolve().is_relative_to(tmp_path.resolve())


def test_reject_scope_without_explicit_preview(rig):
    from hermes_teammates.teammates_tools import handler
    for name in ('teammate_assign', 'teammate_request_changes'):
        result = json.loads(handler(name, lambda: rig.service)(
            {'goal': 'never act', 'teammate': 'worker', 'writable_paths': []}, session_id='owner'))
        assert result['error'] == 'preview_only'
    assert not rig.lifecycle.requests


def test_preview_rejects_inputs_larger_than_host(preview):
    assert preview(goal='x' * 12001)['error'] == 'invalid_preview'
    assert preview(board='x' * 65, kanban_task='t_x')['error'] == 'invalid_preview'


def test_sample_routes_use_real_loader_and_public_handler(rig, tmp_path):
    from pathlib import Path
    from hermes_teammates.teammates_host import load_roster_file
    from hermes_teammates.teammates_tools import handler
    rows, problem, _ = load_roster_file(Path(__file__).parents[1] / 'teammates.preview.yaml')
    assert not problem, problem
    rig.raw.update(teammates=rows, preview_root=str(tmp_path))
    fixture = tmp_path / 'work.txt'
    fixture.write_text('unmodified', encoding='utf-8')
    expected = {'architect': ('neon', 'astra', 'read_only'),
                'researcher': ('helium', 'neon', 'web_only'),
                'developer_routine': ('helium', 'neon', 'scoped_write'),
                'developer_complex': ('neon', 'astra', 'scoped_write'),
                'tester': ('helium', 'neon', 'read_only'),
                'reviewer': ('astra', 'carbon', 'read_only'),
                'debugger': ('neon', 'astra', 'read_only')}
    models = {'helium': 'gemini-helium', 'neon': 'gemini-4-neon',
              'astra': 'gpt-6.3-astra', 'carbon': 'gemini-4-carbon'}
    assert len(rows) == len(expected) * 2
    tool = handler('teammate_assign', lambda: rig.service)
    for role, (primary, backup, access) in expected.items():
        for suffix, label in (('', primary), ('_backup', backup)):
            args: dict = dict(teammate=role + suffix, preview=True, goal='Inspect fixture')
            if access == 'scoped_write':
                args['writable_paths'] = ['work.txt']
            result = json.loads(tool(args, session_id='owner'))
            assert result['ok'] and result['role'] == role and not result['dispatched']
            assert result['access'] == access and result['model'] == models[label]
            assert result['route'] == ('openai-codex' if label == 'astra' else 'agy-acp')
            effort = 'medium' if role + suffix in {'developer_complex', 'developer_routine_backup'} else 'high'
            assert result['reasoning_effort'] == (None if label == 'astra' else effort)
            assert result['quota'] == 'unknown'
    assert not rig.lifecycle.requests and not (tmp_path / 'runs.db').exists()
    assert fixture.read_bytes() == b'unmodified'


def test_supervised_revisions_stop_before_history_lookup(preview, rig):
    result = rig.service.request_changes('owner', 't_ignored', 'Revise this')
    assert result['error'] == 'preview_only'


@pytest.mark.parametrize('bad', [' high', 'high\nextra', 'invalid'])
def test_bad_acp_effort_is_not_a_default(preview, rig, bad):
    rig.raw['teammates']['worker']['reasoning_effort'] = bad
    assert preview()['error'] == 'config_error'


def test_explicit_root_does_not_allow_unmarked_legacy_role(rig, tmp_path):
    rig.raw['preview_root'] = str(tmp_path)
    assert rig.service.assign('owner', 'worker', 'never launch')['error'] == 'config_error'
    assert not rig.lifecycle.requests


def test_roster_displays_configured_effort(rig):
    from hermes_teammates.teammates_tools import render_roster
    rig.raw['teammates'] = {'worker': dict(access='scoped_write', route='agy-acp', model='example-model',
                                         reasoning_effort='medium')}
    rig.host.kanban_available = False
    text = render_roster(rig.service.roster('owner', include_runs=False))
    assert 'example-model / medium' in text


def test_roster_has_no_implied_native_tools(rig):
    from hermes_teammates.teammates_tools import render_roster
    rig.raw['teammates'] = {'worker': dict(access='read_only', route='agy-acp', model='model-id')}
    rig.host.kanban_available = False
    result = rig.service.roster('owner', include_runs=False, teammate='worker')
    row = result['teammates'][0]
    assert row['access'] == 'read_only' and row['preview_only']
    assert row['launch_toolsets'] == [] and row['unsupported'] == []
    assert 'preview only: read_only' in render_roster(result)
    assert not rig.lifecycle.requests


@pytest.mark.parametrize('name', ['teammate_request_changes', 'teammate_chain'])
def test_preview_flag_cannot_be_ignored_by_another_action(rig, name):
    from hermes_teammates.teammates_tools import handler
    reply = json.loads(handler(name, lambda: rig.service)({'preview': True}, session_id='owner'))
    assert reply['error'] == 'invalid_preview'
    assert not rig.lifecycle.requests


def test_no_chained_backups(preview, rig):
    rows = rig.raw['teammates']
    rows['worker_backup'] = dict(rows['worker'])
    rows['worker_backup_backup'] = dict(rows['worker'])
    assert preview(teammate='worker_backup_backup')['error'] == 'config_error'


def test_multiple_files_return_exact_scope_and_root(writer):
    preview, root = writer
    (root / 'other.txt').write_bytes(b'other')
    result = preview(writable_paths=['src/target.txt', 'other.txt'])
    assert result['writable_paths'] == ['src/target.txt', 'other.txt']
    assert result['preview_root'] == str(root.resolve())
    assert result['tools'] == [] and result['approval'] == 'not_granted'
    assert result['quota'] == 'unknown' and result['execution_blocked']