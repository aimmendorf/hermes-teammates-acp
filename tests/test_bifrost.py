"""Loopback fixture only: no external services, Windows credentials or GPU."""
import ctypes
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from test_acp_scope import dispatch

LOCAL = {'route': 'bifrost-local', 'access': 'read_only', 'model': 'fixture', 'automatic_context': True}
WRITER = {'route': 'bifrost-local', 'access': 'scoped_write', 'model': 'fixture', 'staged_writer': True}
FREE = {'route': 'bifrost-free', 'access': 'public_only', 'model': 'pool/public', 'automatic_public': True}
MARKER = 'fake-vk-not-a-credential'
EDIT = {'path': 'm.py', 'op': 'replace', 'target': 'return 1', 'replacement': 'return 2', 'content': ''}
NEW = {'path': 'test_m.py', 'op': 'create', 'target': '', 'replacement': '', 'content': 'assert True\n'}


@pytest.mark.parametrize('value', [None, ''])
def test_spec_directory_default(monkeypatch, tmp_path, value):
    from hermes_teammates import bifrost_runner as bf

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    if value is None:
        monkeypatch.delenv('BIFROST_SPEC_DIR', raising=False)
    else:
        monkeypatch.setenv('BIFROST_SPEC_DIR', value)
    assert bf._directory() == tmp_path / 'ProviderRouter' / 'bifrost'


def test_spec_directory_override(monkeypatch, tmp_path):
    from hermes_teammates import bifrost_runner as bf

    custom = tmp_path / 'gateway files'
    monkeypatch.setenv('BIFROST_SPEC_DIR', str(custom))
    monkeypatch.delenv('LOCALAPPDATA', raising=False)
    assert bf._directory() == custom


@pytest.mark.parametrize('value', ['//host/share', r'\\host\share', r'/\host\share', r'\/host/share'])
def test_spec_directory_rejects_unc(monkeypatch, tmp_path, value):
    from hermes_teammates import bifrost_runner as bf

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('BIFROST_SPEC_DIR', value)
    with pytest.raises(bf.Refused, match=bf._POLICY):
        bf._directory()


@pytest.mark.parametrize('role', [LOCAL, WRITER, FREE])
@pytest.mark.parametrize('bad', [None, 'flag', 'effort', 'toolsets', 'research', 'wrong_flag', 'route', 'missing'])
def test_opt_in(role, bad):
    from hermes_teammates.teammates_config import parse
    value = role.copy()
    flag = next(k for k, v in value.items() if v is True)
    if bad:
        value.update({'flag': {flag: 1}, 'toolsets': {'toolsets': ['web']}, 'effort': {'reasoning_effort': 'low'},
                      'research': {'web_research': True}, 'route': {'route': 'agy-acp'},
                      'wrong_flag': {'automatic_context' if role == FREE else 'automatic_public': True},
                      'missing': {'model': ''}}[bad])
    assert bool(parse({'teammates': {'worker': value}})['config_errors']) == bool(bad)
    value = role.copy()
    value.pop(flag)
    assert parse({'teammates': {'worker': value}})['config_errors']


@pytest.fixture
def gateway(desk, tmp_path, monkeypatch, no_agy_boot):
    from hermes_teammates import bifrost_runner as bf
    from hermes_teammates import win_transport
    from hermes_teammates.review_artifacts import data_dir

    state = SimpleNamespace(posts=[], gets=[], keys=[], code=200, health=200, pause=False,
                            started=threading.Event(), release=threading.Event(), model='actual-model',
                            text='Public answer', usage={'prompt_tokens': 8, 'completion_tokens': 5,
                            'total_tokens': 13, 'prompt_tokens_details': {'cached_tokens': 2}},
                            message={}, finish='stop')

    class Peer(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def send(self, code, body):
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            if code == 307:
                self.send_header('Location', state.swap + '/must-not-follow')
            self.end_headers()
            try:
                self.wfile.write(body)
            except (ConnectionError, OSError):
                return

        def do_GET(self):
            state.gets.append((self.connection.getsockname()[1], self.path, self.headers.get('x-bf-vk')))
            self.send(state.health, b'OK')

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            state.posts.append((self.connection.getsockname()[1], self.path, self.headers.get('x-bf-vk'), body))
            state.started.set()
            if state.pause:
                state.release.wait(6)
            response = {'model': state.model, 'choices': [{'finish_reason': state.finish, 'message': {
                        'role': 'assistant', 'content': state.text, **state.message}}], 'usage': state.usage}
            self.send(state.code, json.dumps(response if state.code == 200 else {'error': MARKER}).encode())

    class Server(ThreadingHTTPServer):
        def server_bind(self):
            # Do not perform a reverse DNS query, even on the test machine.
            import socketserver
            socketserver.TCPServer.server_bind(self)

    servers = [Server(('127.0.0.1', 0), Peer) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    state.base, state.swap = [f'http://127.0.0.1:{s.server_address[1]}' for s in servers]
    state.spec = {'gateway': {'host': '127.0.0.1', 'port': servers[0].server_address[1], 'enforce_governance_header': True,
                              'disable_content_logging': True}, 'providers': {
        'local-llama-swap': {'tier': 'local', 'network_config': {'base_url': state.swap, 'max_retries': 0},
                             'allowed_models': ['*']},
        'pool': {'tier': 'free-cloud', 'network_config': {'max_retries': 0}, 'allowed_models': ['public']}},
        'virtual_keys': {'local-only': {'tier': 'local', 'allowed_providers': ['local-llama-swap']},
                         'free-cloud': {'tier': 'free-cloud', 'allowed_providers': ['pool'],
                                        'allowed_models': ['public'], 'request_max_limit': 10,
                                        'request_reset_duration': '1h'}}}
    state.root = tmp_path / 'provider'
    state.root.mkdir()
    monkeypatch.setattr(bf, '_directory', lambda: state.root)
    monkeypatch.setattr(bf, '_unlock', lambda path: state.keys.append(path.name) or MARKER)
    monkeypatch.setattr(win_transport, 'discover', lambda: None)
    monkeypatch.setenv('HTTP_PROXY', state.swap)
    monkeypatch.setenv('NO_PROXY', '')
    desk.rig.host.bind_runners()
    desk.rig.host.ctx.ask_choice = None
    state.artifacts = data_dir('artifacts')
    state.desk = desk
    state.role = dict(FREE, instructions='Public static')
    desk.rig.raw['teammates'] = {'worker': state.role}
    desk.args.update(goal='Public question', public_brief='Explicit brief', acceptance_check='PRIVATE check')
    state.save = lambda: (state.root / 'spec.json').write_bytes(json.dumps(state.spec).encode())
    state.save()
    try:
        yield state
    finally:
        state.release.set()
        for server in servers:
            server.shutdown()
            server.server_close()
    assert not desk.prompts and not desk.rig.lifecycle.requests


@pytest.fixture
def private(gateway, project_repo, tmp_path):
    state = gateway
    state.role.clear()
    state.role.update(LOCAL)
    state.model = 'local-llama-swap/fixture'
    state.src = tmp_path / 'project'
    state.src.mkdir()
    (state.src / 'm.py').write_bytes(b'def f(): return 1\n')
    (state.src / 'spec').write_bytes(b'PRIVATE spec')
    del state.desk.args['public_brief']
    state.desk.args.update(context='PRIVATE context', source_root=project_repo(state.src), read_paths=['spec'])
    yield state
    assert (state.src / 'm.py').read_bytes() == b'def f(): return 1\n'
    assert (state.src / 'spec').read_bytes() == b'PRIVATE spec' and not (state.src / NEW['path']).exists()


def writer(state):
    state.role.clear()
    state.role.update(WRITER)
    state.desk.args['writable_paths'] = ['m.py', NEW['path']]
    state.text = json.dumps({'summary': 'Fixed', 'edits': [EDIT, NEW]})


def row(state, run):
    with state.desk.rig.store() as store:
        return dict(store.get(run['run_id'], 'owner'))


@pytest.mark.parametrize('limit', [0, True, 1.5, 250, 500, 501])
def test_free_cloud_budget(gateway, limit):
    gateway.spec['virtual_keys']['free-cloud']['request_max_limit'] = limit
    gateway.save()
    result = dispatch(gateway.desk)
    if limit in (250, 500):
        assert result['kanban_outcome'] == 'review' and len(gateway.posts) == 1
    else:
        assert result['kanban_outcome'] == 'blocked'
        assert not gateway.gets and not gateway.posts and not gateway.keys


@pytest.fixture
def routed(gateway):
    gateway.role['model'] = 'free-fast'
    gateway.model = '@cf/openai/gpt-oss-120b'
    gateway.spec['providers']['backup'] = {
        'tier': 'free-cloud', 'network_config': {'max_retries': 0}, 'allowed_models': [gateway.model]}
    policy = gateway.spec['virtual_keys']['free-cloud']
    policy['allowed_providers'].append('backup')
    policy['allowed_models'].append(gateway.model)
    gateway.spec['routing_aliases'] = {
        'free-fast': {'virtual_key': 'free-cloud', 'primary': 'pool/public',
                      'fallbacks': ['pool/public', 'backup/' + gateway.model]},
        'free-structured': {'virtual_key': 'free-cloud', 'primary': 'backup/' + gateway.model}}
    gateway.save()
    return gateway


@pytest.mark.parametrize('name', ['free-fast', 'free-structured'])
def test_routing_alias_sent_verbatim(routed, name):
    routed.role['model'] = name
    saved = row(routed, dispatch(routed.desk))
    assert saved['kanban_outcome'] == 'review', saved['error']
    assert saved['model'] == name and f'Requested: {name} | Served: {routed.model}' in saved['summary']
    post, = routed.posts
    assert post[3]['model'] == name and 'PRIVATE' not in str(post[3])
    assert routed.keys == ['free-cloud.dpapi'] and not routed.gets


@pytest.mark.parametrize('rules', [None, [], {}, {'free-fast': []},
                                   {'free-fast': {'virtual_key': 'local-only', 'primary': 'pool/public'}},
                                   {'free-fast': {'virtual_key': 'free-cloud'}},
                                   {'free-fast': {'virtual_key': 'free-cloud', 'primary': 'pool/public',
                                                  'fallbacks': 'pool/public'}}])
def test_invalid_alias_table_or_rule(gateway, rules):
    gateway.role['model'] = 'free-fast'
    gateway.spec['routing_aliases'] = rules
    gateway.save()
    assert_policy_block(gateway)


def test_missing_alias_table(gateway):
    gateway.role['model'] = 'free-fast'
    assert_policy_block(gateway)


def assert_policy_block(gateway):
    from hermes_teammates import bifrost_runner as bf

    with pytest.raises(bf.Refused, match=bf._POLICY):
        bf._target(gateway.role)
    assert dispatch(gateway.desk)['kanban_outcome'] == 'blocked'
    assert not (gateway.keys or gateway.posts or gateway.gets)


@pytest.mark.parametrize('position', ['primary', 'last_fallback'])
@pytest.mark.parametrize('issue', ['local', 'provider', 'provider_model', 'key_model', 'unqualified',
                                   'empty', 'non_string', 'retries', 'boolean', 'bad_network', 'bad_models'])
def test_checks_every_alias_target(routed, position, issue):
    rule = routed.spec['routing_aliases']['free-fast']
    config = routed.spec['providers']['backup']
    policy = routed.spec['virtual_keys']['free-cloud']
    # Only the slot under test uses the backup provider; all other targets remain valid.
    rule['fallbacks'][-1] = 'pool/public'
    target = 'backup/' + routed.model
    if issue == 'provider':
        policy['allowed_providers'].remove('backup')
    elif issue == 'provider_model':
        config['allowed_models'] = ['public']
    elif issue == 'key_model':
        policy['allowed_models'].remove(routed.model)
    elif issue in ('retries', 'boolean'):
        config['network_config']['max_retries'] = 1 if issue == 'retries' else False
    elif issue == 'bad_network':
        config['network_config'] = None
    elif issue == 'bad_models':
        config['allowed_models'] = routed.model
    else:
        target = {'local': 'local-llama-swap/fixture', 'unqualified': 'free-structured',
                  'empty': 'backup/', 'non_string': None}[issue]
    if position == 'primary':
        rule['primary'] = target
    else:
        rule['fallbacks'].append(target)
    routed.save()
    assert_policy_block(routed)


@pytest.mark.parametrize('issue', ['unused_tier', 'local_allowed', 'bad_providers', 'bad_models', 'reset', 'cap'])
def test_alias_requires_free_cloud_policy(routed, issue):
    policy = routed.spec['virtual_keys']['free-cloud']
    if issue == 'unused_tier':
        routed.spec['providers']['unused'] = {'tier': 'paid'}
        policy['allowed_providers'].append('unused')
    elif issue == 'local_allowed':
        routed.spec['providers']['local-llama-swap']['tier'] = 'free-cloud'
        policy['allowed_providers'].append('local-llama-swap')
    else:
        policy.update({'bad_providers': {'allowed_providers': 'pool,backup'},
                       'bad_models': {'allowed_models': 'public,' + routed.model},
                       'reset': {'request_reset_duration': '1d'}, 'cap': {'request_max_limit': 501}}[issue])
    routed.save()
    assert_policy_block(routed)


def test_qualified_model_ignores_alias_table(gateway):
    gateway.spec['routing_aliases'] = None
    gateway.save()
    assert dispatch(gateway.desk)['kanban_outcome'] == 'review'
    assert gateway.posts[0][3]['model'] == 'pool/public'


def test_local_ignores_cloud_alias(private):
    private.role['model'] = private.model = 'free-fast'
    private.spec['routing_aliases'] = {'free-fast': {'virtual_key': 'free-cloud', 'primary': 'pool/public'}}
    private.save()
    assert dispatch(private.desk)['kanban_outcome'] == 'review'
    assert private.keys == ['local-only.dpapi'] and private.gets[0][1] == '/health'
    post, = private.posts
    assert post[3]['model'] == 'local-llama-swap/free-fast'


def test_cloudflare_alias(gateway):
    from hermes_teammates.teammates_config import parse

    alias = '@cf/openai/gpt-oss-120b'
    provider = 'cloudflare-free'
    model = f'{provider}/{alias}'
    gateway.role['model'] = gateway.model = model
    assert not parse({'teammates': {'worker': gateway.role}})['config_errors']
    gateway.spec['providers'][provider] = {'tier': 'free-cloud', 'allowed_models': [alias],
                                           'network_config': {'max_retries': 0}}
    policy = gateway.spec['virtual_keys']['free-cloud']
    policy['allowed_providers'].append(provider)
    policy['allowed_models'].append(alias)
    policy['request_max_limit'] = 250
    gateway.save()
    saved = row(gateway, dispatch(gateway.desk))
    assert saved['kanban_outcome'] == 'review' and saved['model'] == model
    post, = gateway.posts
    assert post[3]['model'] == model and model in saved['summary']


def test_cloudflare_served_model(gateway):
    gateway.model = '@cf/openai/gpt-oss-120b'
    saved = row(gateway, dispatch(gateway.desk))
    assert saved['kanban_outcome'] == 'review' and gateway.model in saved['summary']


def test_public_wire_and_receipt(gateway, caplog):
    g = gateway
    plan = g.desk.stage()
    assert plan['input_visibility'] == 'public' and plan['approval'] == 'policy' and not g.keys
    role, = g.desk.rig.service.roster('owner', teammate='worker', include_runs=False)['teammates']
    assert role['admission'] == 'automatic' and not role['launch_toolsets']
    result = dispatch(g.desk)
    saved = row(g, result)
    assert saved['kanban_outcome'] == 'review' and saved['provider'] == saved['requested_route'] == 'bifrost-free'
    assert saved['usage_source'] == 'final' and saved['tokens_cache_write'] is None
    assert (saved['tokens_input'], saved['tokens_output'], saved['tokens_cache_read'], saved['tokens_total']) == (6, 5, 2, 13)
    assert saved['model'] == 'pool/public' and all(s in saved['summary'] for s in ('pool/public', g.model, g.text))
    assert json.loads(saved['handle_json'])['kind'] == 'teammates.bifrost.public.v1'
    (port, path, auth, body), = g.posts
    assert port == g.spec['gateway']['port'] and path == '/v1/chat/completions' and auth == MARKER
    assert g.keys == ['free-cloud.dpapi'] and not g.gets
    assert MARKER not in str(saved) + caplog.text + str(g.desk.snapshot())
    assert 'PRIVATE' not in str(body) and g.desk.card not in str(body)
    assert set(body) == {'model', 'messages', 'stream'} and body['stream'] is False
    system, user = body['messages']
    assert system == {'role': 'system', 'content': 'Public static'}
    assert json.loads(user['content']) == {'goal': 'Public question', 'public_brief': 'Explicit brief'}


@pytest.mark.parametrize('channel', ['read_paths', 'source_root', 'writable_paths', 'edit_plan', 'context',
                                     'follow_up', 'source_run_ids', 'public_brief', 'feedback'])
def test_public_refuses_private_channels(gateway, channel):
    d = gateway.desk
    before = d.snapshot()
    if channel == 'public_brief':
        del d.args[channel]
    else:
        d.args[channel] = [] if channel.endswith('paths') else 'PRIVATE'
    assert not d.call()['ok'] and not gateway.posts and not gateway.keys
    assert before == d.snapshot()


@pytest.mark.parametrize('mode', ['review', 'writer'])
def test_staged_private(private, mode):
    if mode == 'writer':
        writer(private)
    g = private
    saved = row(g, dispatch(g.desk))
    assert saved['kanban_outcome'] == 'review', saved['error']
    assert json.loads(saved['handle_json'])['kind'] == f'teammates.bifrost.{mode}.v1'
    assert g.keys == ['local-only.dpapi'] and g.gets == [(int(g.swap.rsplit(':', 1)[1]), '/health', None)]
    (port, path, auth, body), = g.posts
    assert port == g.spec['gateway']['port'] and path == '/v1/chat/completions'
    assert auth == MARKER and body['model'] == 'local-llama-swap/fixture'
    assert 'tools' not in body and 'PRIVATE spec' in str(body) and 'PRIVATE context' in str(body)
    assert str(g.src) not in str(body)
    if mode == 'writer':
        bundle = g.artifacts / saved['run_id']
        assert body['response_format']['json_schema']['strict'] is True
        assert (bundle / 'staged/m.py').read_bytes() == b'def f(): return 2\n'
        assert (bundle / 'staged/test_m.py').read_bytes() == b'assert True\n'
        assert (bundle / 'changes.diff').is_file() and (bundle / 'manifest.json').is_file()


@pytest.mark.parametrize('issue', ['429', 'echo', 'bad_usage', 'tool', 'truncated', 'redirect', 'unlock'])
def test_no_retry_no_secrets(gateway, issue, monkeypatch, caplog):
    from hermes_teammates import bifrost_runner as bf
    g = gateway
    if issue == 'unlock':
        def broken(_):
            raise OSError(MARKER)
        monkeypatch.setattr(bf, '_unlock', broken)
    elif issue == '429':
        g.code = 429
    elif issue == 'redirect':
        g.code = 307
    elif issue == 'tool':
        g.message = {'tool_calls': [{'name': 'shell'}]}
    elif issue == 'echo':
        g.text = MARKER
    elif issue == 'truncated':
        g.finish = 'length'
    else:
        g.usage['total_tokens'] = True
    saved = row(g, dispatch(g.desk))
    assert saved['kanban_outcome'] == 'blocked' and not g.gets
    assert len(g.posts) == (0 if issue == 'unlock' else 1)
    assert MARKER not in str(saved) + caplog.text + str(g.desk.snapshot())
    if issue == '429':
        assert '429' in saved['error']


@pytest.mark.parametrize('issue', ['gpu', '503', 'wrong', 'foreign', 'bad-json', 'scope', 'create', 'empty'])
def test_local_refusal(private, issue):
    g = private
    writer(g)
    if issue == 'gpu':
        g.health = 503
    elif issue == '503':
        g.code = 503
    elif issue in ('wrong', 'foreign'):
        g.model = 'wrong' if issue == 'wrong' else 'pool/fixture'
    elif issue == 'bad-json':
        g.text = 'not-json'
    else:
        bad = {'scope': [EDIT, dict(EDIT, path='spec')], 'create': [dict(NEW, path='m.py')], 'empty': []}
        g.text = json.dumps({'summary': 'not valid', 'edits': bad[issue]})
    saved = row(g, dispatch(g.desk))
    assert saved['kanban_outcome'] == 'blocked' and not list(g.artifacts.iterdir())
    assert len(g.posts) == (0 if issue == 'gpu' else 1)
    if issue in ('gpu', '503'):
        assert 'gpu_paused' in saved['error']


@pytest.mark.parametrize('bad', ['gateway', 'swap', 'header', 'provider', 'logging', 'retries'])
def test_no_network_on_unsafe_configuration(private, bad):
    g = private
    local = g.spec['providers']['local-llama-swap']['network_config']
    if bad == 'gateway':
        g.spec['gateway']['host'] = 'example.org'
    elif bad == 'swap':
        local['base_url'] = 'http://***@outside.example:8090'
    elif bad == 'provider':
        g.spec['virtual_keys']['local-only']['allowed_providers'].append('pool')
    elif bad == 'retries':
        local['max_retries'] = 1
    else:
        g.spec['gateway']['enforce_governance_header' if bad == 'header' else 'disable_content_logging'] = False
    g.save()
    assert dispatch(g.desk)['kanban_outcome'] == 'blocked'
    assert not (g.gets or g.posts or g.keys)


def test_large_prompt_before_dispatch(private):
    (private.src / 'spec').write_bytes(b'x' * 131073)
    try:
        result = private.desk.call()
        assert result['error'] == 'invalid_scope' and not private.gets
        assert result['message'] == 'Staged request must fit in 128 KiB of UTF-8 JSON.'
    finally:
        (private.src / 'spec').write_bytes(b'PRIVATE spec')


def test_prompt_caps_by_route():
    from hermes_teammates.route_policy import MAX_CODEX_PROMPT_BYTES, MAX_PROMPT_BYTES, max_prompt_bytes

    assert (MAX_PROMPT_BYTES, MAX_CODEX_PROMPT_BYTES) == (128 * 1024, 384 * 1024)
    codex = {'route': 'openai-codex', 'model': 'm'}
    assert max_prompt_bytes(dict(codex, access='read_only')) == MAX_CODEX_PROMPT_BYTES
    assert max_prompt_bytes(dict(codex, access='scoped_write', staged_writer=True)) == MAX_CODEX_PROMPT_BYTES
    assert max_prompt_bytes(dict(codex, access='scoped_write')) == MAX_PROMPT_BYTES
    for role in (LOCAL, WRITER, FREE):
        assert max_prompt_bytes(role) == MAX_PROMPT_BYTES


@pytest.mark.parametrize('mode', ['review', 'writer'])
@pytest.mark.parametrize('extra', [0, 1])
def test_local_exact_request_cap(private, mode, extra):
    from hermes_teammates.bifrost_runner import request_body
    from hermes_teammates.route_policy import MAX_PROMPT_BYTES

    g = private
    if mode == 'writer':
        writer(g)
    plan = g.desk.stage()
    assert plan.get('approval') == 'policy', plan
    names = plan['writable_paths'] + plan['read_paths']
    files = {n: (g.src / n).read_bytes() for n in names if (g.src / n).exists()}
    pad = MAX_PROMPT_BYTES - len(request_body(plan, files)) + extra
    (g.src / 'spec').write_bytes(b'PRIVATE spec' + b'x' * pad)
    try:
        if extra:
            result = g.desk.call()
            assert result['error'] == 'invalid_scope' and not (g.gets or g.posts or g.keys)
            assert result['message'] == 'Staged request must fit in 128 KiB of UTF-8 JSON.'
            return
        saved = row(g, dispatch(g.desk))
        assert saved['kanban_outcome'] == 'review', saved['error']
        (_, _, _, body), = g.posts
        assert len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()) == MAX_PROMPT_BYTES
    finally:
        (g.src / 'spec').write_bytes(b'PRIVATE spec')


@pytest.mark.parametrize('size', [64000, 64001])
def test_local_context_limit(private, size):
    g = private
    g.desk.args['context'] = 'c' * size
    if size > 64000:
        before = g.desk.snapshot()
        result = g.desk.call()
        assert result['error'] == 'invalid_preview' and not (g.gets or g.posts or g.keys)
        assert before == g.desk.snapshot()
        return
    saved = row(g, dispatch(g.desk))
    assert saved['kanban_outcome'] == 'review', saved['error']
    (_, _, _, body), = g.posts
    assert json.loads(body['messages'][-1]['content'])['context'] == 'c' * size


def test_cancel_private_request(private):
    writer(private)
    private.pause = True
    d = private.desk
    run = d.call()['run_id']
    assert private.started.wait(4)
    stop = d.tools.handler('teammate_stop', lambda: d.rig.service)
    assert json.loads(stop({'run_id': run, 'reason': 'stop'}, session_id='owner'))['ok']
    wait = d.tools.handler('teammate_wait', lambda: d.rig.service)
    result = json.loads(wait({'run_ids': [run], 'wait_seconds': 3}, session_id='owner'))['done'][0]
    assert result['status'] == 'cancelled' and result['kanban_outcome'] == 'blocked'
    assert not list(private.artifacts.iterdir()) and len(private.posts) == 1


def test_current_user_dpapi_memory_only(tmp_path, monkeypatch):
    from hermes_teammates import bifrost_runner as bf
    blob = b'\x01\x00\x00\x00ciphertext'
    path = tmp_path / 'virtual.dpapi'
    path.write_bytes(blob.hex().encode())
    secret = MARKER.encode('utf-16-le')
    memory = ctypes.create_string_buffer(secret)
    released = []

    def unprotect(source, desc, entropy, reserved, prompt, flags, output):
        assert not any((desc, entropy, reserved, prompt)) and flags == 1
        value = ctypes.cast(source, ctypes.POINTER(bf._Blob)).contents
        assert ctypes.string_at(value.data, value.size) == blob
        out = ctypes.cast(output, ctypes.POINTER(bf._Blob)).contents
        out.size, out.data = len(secret), ctypes.addressof(memory)
        return 1

    def free(ptr):
        assert ptr.value == ctypes.addressof(memory) and not any(memory.raw)
        released.append(True)

    api = SimpleNamespace(crypt32=SimpleNamespace(CryptUnprotectData=unprotect), kernel32=SimpleNamespace(LocalFree=free))
    monkeypatch.setattr(bf.ctypes, 'windll', api, raising=False)
    assert bf._unlock(path) == MARKER and released == [True]
    assert list(tmp_path.glob('*.dpapi')) == [path] and path.read_bytes() == blob.hex().encode()
    api.crypt32.CryptUnprotectData = lambda *args: 0
    with pytest.raises(bf.Refused, match='key unavailable'):
        bf._unlock(path)


@pytest.mark.parametrize('mode', ['review', 'writer', 'public'])
def test_dead_owner_recovery_does_not_dispatch(request, mode, monkeypatch):
    from hermes_teammates import recovery
    from hermes_teammates.bifrost_runner import BifrostRunner
    gateway = request.getfixturevalue('gateway' if mode == 'public' else 'private')
    d = gateway.desk
    if mode == 'writer':
        writer(gateway)
    monkeypatch.setattr(BifrostRunner, 'start', lambda self, handle: None)
    run = d.call()
    saved = row(gateway, run)
    handle = d.rig.host.handle_from_dict(json.loads(saved['handle_json']))
    assert handle.matches(saved) and not handle.matches(dict(saved, requested_route='agy-acp'))
    assert d.rig.host.service_for(handle).kind == handle.kind
    monkeypatch.setattr(recovery, 'dead', lambda *args: True)
    d.rig.service.recover()
    interrupted = row(gateway, run)
    assert interrupted['status'] == 'interrupted' and interrupted['kanban_outcome'] == 'blocked'
    assert not gateway.keys and not gateway.posts


def test_deadline_closes_stalled_request(gateway):
    gateway.pause = True
    saved = row(gateway, dispatch(gateway.desk, time_limit_seconds=1))
    assert saved['status'] == 'failed' and saved['kanban_outcome'] == 'blocked' and len(gateway.posts) == 1


@pytest.mark.parametrize('case', ['local-prefix', 'revision', 'public-tier', 'free-alias', 'free-limit'])
def test_routing_and_privacy(gateway, case):
    g = gateway
    if case == 'local-prefix':
        g.role.clear()
        g.role.update(LOCAL, model='local-llama-swap/fixture')
        g.model = 'fixture'
        del g.desk.args['public_brief']
        assert dispatch(g.desk, context='text only')['kanban_outcome'] == 'review'
        assert g.posts[0][3]['model'] == 'local-llama-swap/fixture'
        return
    if case == 'revision':
        assert dispatch(g.desk)['kanban_outcome'] == 'review'
        g.text = 'PRIVATE previous answer is not part of the next input'
        assert dispatch(g.desk, name='teammate_request_changes', feedback='PRIVATE revision')['kanban_outcome'] == 'review'
        assert g.posts[0][3] == g.posts[1][3] and 'PRIVATE' not in str(g.posts[1][3])
        return
    if case == 'public-tier':
        g.spec['virtual_keys']['free-cloud']['allowed_providers'].append('local-llama-swap')
    elif case == 'free-alias':
        g.role['model'] = 'pool/not-free'
    else:
        g.spec['virtual_keys']['free-cloud']['request_max_limit'] = 501
    g.save()
    assert dispatch(g.desk)['kanban_outcome'] == 'blocked'
    assert not g.gets and not g.posts and not g.keys
