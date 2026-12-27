"""Isolated SDK stream through the real supervised handler, store and board."""
import hashlib
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROLE = 'developer_complex_backup'
MODEL = 'gpt-6.3-astra'
EDIT = {'op': 'replace', 'path': 'src.py', 'target': 'return 1', 'replacement': 'return 2', 'content': ''}
CREATE = {'op': 'create', 'path': 'tests/test_result.py', 'target': '', 'replacement': '', 'content': 'assert 3 == 3\n'}


@pytest.fixture
def writer(desk, tmp_path, project_repo, monkeypatch):
    import httpx
    import openai
    from hermes_teammates import win_transport
    from hermes_teammates.review_artifacts import data_dir
    from hermes_teammates.teammates_host import load_roster_file

    roles, error, _ = load_roster_file(str(Path(__file__).resolve().parents[1] / 'teammates.preview.yaml'))
    assert not error
    desk.rig.raw['teammates'] = roles
    desk.rig.host.ctx.ask_choice = None
    monkeypatch.setattr(win_transport, 'discover', lambda: None)
    desk.rig.host.bind_runners()
    desk.rig.host.features = lambda: {'route': None, 'reasoning_effort': False}
    source = tmp_path / 'project'
    source.mkdir()
    (source / 'src.py').write_bytes(b'def result():\n    return 1\n# aaa\n')
    (source / 'spec.txt').write_bytes(b'expected result: 3')
    (source / 'unlisted').write_bytes(b'UNLISTED')
    desk.args.update(teammate=ROLE, source_root=project_repo(source), writable_paths=['src.py', CREATE['path']],
                     read_paths=['spec.txt'], goal='Meet the spec and add a test.')
    desk.source = source
    desk.saved = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
    desk.artifacts = data_dir('artifacts')
    desk.requests = []
    desk.edits = [EDIT, dict(EDIT, target='return 2', replacement='return 3'), CREATE]
    desk.model = MODEL
    desk.usage = {'input_tokens': 12, 'output_tokens': 9, 'total_tokens': 21,
                      'input_tokens_details': {'cached_tokens': 4}, 'output_tokens_details': {'reasoning_tokens': 3}}
    desk.before_reply = lambda: None

    def receive(request):
        desk.requests.append(json.loads(request.content))
        desk.before_reply()
        text = getattr(desk, 'raw_reply', json.dumps({'summary': 'Updated result.', 'edits': desk.edits}))
        message = {'type': 'message', 'role': 'assistant', 'id': 'msg_1', 'status': 'completed',
                       'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}
        response = {'id': 'resp_1', 'object': 'response', 'model': desk.model, 'created_at': 1, 'status': 'completed',
                        'usage': desk.usage, 'output': [message]}
        event = {'type': 'response.completed', 'sequence_number': 0, 'response': response}
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              content='event: response.completed\ndata: ' + json.dumps(event) + '\n\n')

    def resolve(provider, *, model, raw_codex):
        assert provider == 'openai-codex' and model == roles[ROLE]['model'] and raw_codex
        return openai.OpenAI(api_key='test-fixture', base_url='https://fixture.invalid',
                             http_client=httpx.Client(transport=httpx.MockTransport(receive))), model

    monkeypatch.setitem(sys.modules, 'agent.auxiliary_client', SimpleNamespace(resolve_provider_client=resolve))
    yield desk
    assert not desk.prompts and not desk.rig.lifecycle.requests
    assert not (source / 'tests').exists()
    assert all((source / n).read_bytes() == data for n, data in desk.saved.items())


@pytest.mark.parametrize('served', ['codex-custom-model', 'codex-custom-model-latest'])
def test_custom_writer_model(writer, served):
    from test_acp_scope import dispatch

    requested = 'codex-custom-model'
    writer.rig.raw['teammates'][ROLE]['model'] = requested
    writer.model = served
    row = dispatch(writer)
    body, = writer.requests
    assert body['model'] == row['model'] == requested
    assert body['tools'] == [] and body['tool_choice'] == 'none'
    if served == requested:
        assert row['status'] == 'succeeded' and row['kanban_outcome'] == 'review'
        assert (writer.artifacts / row['run_id'] / 'changes.diff').is_file()
    else:
        assert row['status'] == 'failed' and row['kanban_outcome'] == 'blocked'
        assert not list(writer.artifacts.iterdir())


def test_writer_model_boundary():
    from hermes_teammates.teammates_config import MAX_LABEL, codex_writer_role

    role = dict(route='openai-codex', access='scoped_write', staged_writer=True)
    assert codex_writer_role(dict(role, model='m' * MAX_LABEL))
    assert not codex_writer_role(role)
    for invalid in (None, 123, '', ' ', ' a', 'b ', 'a\nb', 'm\x00', 'a\x7fb', 'm' * (MAX_LABEL + 1)):
        assert not codex_writer_role(dict(role, model=invalid))


def test_writer_survives_invalid_peer(writer):
    from test_acp_scope import dispatch

    writer.rig.raw['teammates']['experimental_role'] = {'unknown_key': True}
    service = writer.rig.service
    roster = service.roster('owner', teammate=ROLE, include_runs=False)
    assert roster['config_errors'] and roster['invalid_teammates'][0]['name'] == 'experimental_role'
    role, = roster['teammates']
    assert role['admission'] == 'automatic' and not role['preview_only']
    result = service.recommend(dict(capability='write_small', top_k=10))
    assert ROLE in {r['teammate'] for r in result['ranked']}
    assert ('experimental_role', 'invalid_role') in {(r['teammate'], r['reason']) for r in result['excluded']}
    assert writer.stage()['approval'] == 'policy'
    assert dispatch(writer)['status'] == 'succeeded'


def test_codex_staged_writer(writer):
    from test_acp_scope import dispatch

    roster = writer.rig.service.roster('owner', teammate=ROLE, include_runs=False)
    role = roster['teammates'][0]
    assert role.get('admission') == 'automatic' and not role['preview_only'] and not role['launch_toolsets']
    before = writer.snapshot()
    preview = writer.stage()
    assert preview.get('approval') == 'policy' and not preview['dispatched'] and preview['tools'] == [], preview
    assert before == writer.snapshot() and not writer.requests
    row = dispatch(writer)
    assert row['kanban_outcome'] == 'review' and row['status'] == 'succeeded', row
    assert row['model'] == MODEL and row['tokens_total'] == 21 and row['usage_issue'] is None
    assert row['tokens_input'] == 8 and row['tokens_cache_read'] == 4 and row['tokens_reasoning'] == 3
    body, = writer.requests
    assert body['tools'] == [] and body['tool_choice'] == 'none' and body['model'] == MODEL
    assert body['stream'] is True and body['store'] is False
    fmt = body['text']['format']
    assert fmt['type'] == 'json_schema' and fmt['strict'] is True
    top = fmt['schema']
    item = top['properties']['edits']['items']
    assert top['additionalProperties'] is item['additionalProperties'] is False
    assert set(top['required']) == {'summary', 'edits'}
    assert set(item['required']) == {'op', 'path', 'target', 'replacement', 'content'}
    assert set(item['properties']['op']['enum']) == {'replace', 'create'}
    assert not any(secret in str(body) for secret in ('UNLISTED', 'PRIVATE', 'edit_plan', writer.source.parent.name))
    prompt = json.loads(body['input'][0]['content'])
    assert prompt['files'] == {'src.py': writer.saved['src.py'].decode(), 'spec.txt': 'expected result: 3'}
    assert prompt['new_paths'] == [CREATE['path']] and prompt['read_paths'] == ['spec.txt']
    assert prompt['writable_paths'] == writer.args['writable_paths']
    bundle = writer.artifacts / row['run_id']
    diff = (bundle / 'changes.diff').read_bytes()
    manifest = json.loads((bundle / 'manifest.json').read_bytes())
    assert manifest['diff_sha256'] == hashlib.sha256(diff).hexdigest()
    assert set(manifest['files']) == set(prompt['writable_paths'])
    assert (bundle / 'staged/src.py').read_bytes() == writer.saved['src.py'].replace(b'1', b'3')
    assert (bundle / 'staged' / CREATE['path']).read_bytes() == CREATE['content'].encode()
    assert not (bundle / 'staged/spec.txt').exists()
    assert b'--- /dev/null' in diff and 'Updated result.' in row['summary'] and str(bundle) in row['summary']


@pytest.mark.parametrize('case', [
    'out-of-scope', 'protected', 'traversal', 'create-overwrite', 'duplicate-create', 'replace-absent',
    'ambiguous', 'missing', 'empty-target', 'identical', 'empty-edits', 'net-zero', 'malformed', 'duplicate-key',
    'extra-field', 'missing-field', 'wrong-type', 'unknown-op', 'nul', 'surrogate', 'oversize', 'bad-model',
    'bad-usage', 'missing-usage', 'changed-source', 'prose',
])
def test_block_entire_batch(writer, case):
    from hermes_teammates.route_policy import MAX_INPUT
    from test_acp_scope import dispatch

    # Include a valid change first: a rejected tail must never publish a partial patch.
    writer.edits = [EDIT]
    bad: dict = dict(EDIT, target='return 2', replacement='return 4')
    if case == 'out-of-scope':
        bad = dict(CREATE, path='not_approved.py')
    elif case == 'protected':
        bad.update(path='spec.txt', target='result')
    elif case == 'traversal':
        bad['path'] = 'tests/../src.py'
    elif case == 'create-overwrite':
        bad = dict(CREATE, path='src.py')
    elif case == 'duplicate-create':
        writer.edits.append(CREATE)
        bad = CREATE
    elif case == 'replace-absent':
        writer.edits.append(CREATE)
        bad.update(path=CREATE['path'], target='assert')
    elif case == 'ambiguous':
        bad['target'] = 'aa'  # Overlapping matches in aaa.
    elif case == 'missing':
        bad['target'] = 'return 1'  # No longer present after the first edit.
    elif case == 'empty-target':
        bad['target'] = ''
    elif case == 'identical':
        bad['replacement'] = bad['target']
    elif case == 'net-zero':
        bad['replacement'] = 'return 1'
    elif case == 'extra-field':
        bad['unexpected'] = 'ignored?'
    elif case == 'missing-field':
        del bad['content']
    elif case == 'wrong-type':
        bad['content'] = None
    elif case == 'unknown-op':
        bad['op'] = 'delete'
    elif case == 'nul':
        bad = dict(CREATE, content='a\0b')
    elif case == 'surrogate':
        bad = dict(CREATE, content='\ud800')
    elif case == 'oversize':
        bad = dict(CREATE, content='é' * (MAX_INPUT // 2 + 1))
    elif case == 'bad-model':
        writer.model = MODEL + '-latest'
    elif case == 'bad-usage':
        writer.usage['total_tokens'] += 1
    elif case == 'missing-usage':
        writer.usage = None
    elif case == 'changed-source':
        def change():
            p = writer.source / 'spec.txt'
            p.rename(writer.source / 'old-spec.txt')
            p.write_bytes(writer.saved['spec.txt'])  # Same bytes, new identity.
        writer.before_reply = change
    elif case == 'empty-edits':
        writer.raw_reply = '{"summary":"fixed", "edits":[]}'
    elif case == 'malformed':
        writer.raw_reply = '{"summary":'
    elif case == 'duplicate-key':
        writer.raw_reply = '{"summary":"a","summary":"b","edits":' + json.dumps([EDIT]) + '}'
    elif case == 'prose':
        writer.raw_reply = 'Here: ' + json.dumps({'summary': 'fix', 'edits': [EDIT]})
    else:
        pytest.fail(case)
    writer.edits.append(bad)
    row = dispatch(writer)
    assert len(writer.requests) == 1
    assert row['status'] == 'failed' and row['kanban_outcome'] == 'blocked', row
    assert not list(writer.artifacts.iterdir())


def test_cancellation_before_reply(writer):
    entered, release = threading.Event(), threading.Event()

    def pause():
        entered.set()
        assert release.wait(10)

    writer.before_reply = pause
    run = writer.call()['run_id']
    try:
        assert entered.wait(5)
        stop = writer.tools.handler('teammate_stop', lambda: writer.rig.service)
        assert json.loads(stop({'run_id': run, 'reason': 'Stop'}, session_id='owner'))['ok']
    finally:
        release.set()
    wait = writer.tools.handler('teammate_wait', lambda: writer.rig.service)
    row = json.loads(wait({'run_ids': [run], 'wait_seconds': 5}, session_id='owner'))['done'][0]
    assert row['status'] == 'cancelled' and row['kanban_outcome'] == 'blocked'
    assert not list(writer.artifacts.iterdir()) and len(writer.requests) == 1


@pytest.mark.parametrize('case', ['flag', 'inject', 'model', 'toolsets', 'effort', 'fixture', 'overlap',
                                  'missing-read', 'total-bytes', 'escaping', 'context', 'subclass', 'stale'])
def test_writer_denied_before_claim(writer, case):
    from hermes_teammates.codex_writer import CodexStagedWriter
    from hermes_teammates.route_policy import MAX_CODEX_PROMPT_BYTES

    role = writer.rig.raw['teammates'][ROLE]
    before = writer.snapshot()
    if case in ('flag', 'inject'):
        role.pop('staged_writer')
        writer.args.pop('read_paths')
        writer.args['writable_paths'] = ['src.py']
        if case == 'inject':
            writer.args['staged_writer'] = True
    elif case == 'model':
        for value in ('', ' ', ' leading', 'trailing ', 'model\nid', 'model\x00id'):
            role['model'] = value
            result = writer.call()
            assert not result['ok'] and not result.get('run_id'), result
            assert before == writer.snapshot() and not writer.requests and not list(writer.artifacts.iterdir())
        return
    elif case == 'toolsets':
        role['toolsets'] = ['file']
    elif case == 'effort':
        role['reasoning_effort'] = 'high'
    elif case == 'fixture':
        writer.args['edit_plan'] = []
    elif case == 'overlap':
        writer.args['read_paths'] = ['src.py']
    elif case == 'missing-read':
        writer.args['read_paths'] = ['absent']
    elif case in ('total-bytes', 'escaping'):
        char = 'é' if case == 'total-bytes' else '\n'
        for name in ['src.py', 'spec.txt']:
            writer.saved[name] = (char * (MAX_CODEX_PROMPT_BYTES // 4)).encode()
            (writer.source / name).write_bytes(writer.saved[name])
    elif case == 'context':
        writer.args['context'] = 'unexpected'
    elif case == 'subclass':
        class Other(CodexStagedWriter):
            pass
        writer.rig.host.writer = Other()
    elif case == 'stale':
        writer.args['preview_id'] = writer.stage()['preview_id']
        role['instructions'] += ' changed'
    result = writer.call()
    assert not result['ok'] and not result.get('run_id'), result
    if case in ('total-bytes', 'escaping'):
        assert result['error'] == 'invalid_scope' and result['message'] == 'Staged request must fit in 384 KiB of UTF-8 JSON.'
    assert before == writer.snapshot() and not writer.requests and not list(writer.artifacts.iterdir())


def test_writer_revision_and_absent_only(writer):
    from test_acp_scope import dispatch

    writer.args['writable_paths'] = [CREATE['path']]
    writer.edits = [CREATE]
    first = dispatch(writer)
    assert first['kanban_outcome'] == 'review'
    writer.edits = [dict(CREATE, content='assert 4 == 4\n')]
    second = dispatch(writer, name='teammate_request_changes', feedback='Use a second example.')
    assert second['kanban_outcome'] == 'review' and second['run_id'] != first['run_id']
    assert len(writer.requests) == 2
    assert json.loads(writer.requests[-1]['input'][0]['content'])['feedback'] == 'Use a second example.'
    assert (writer.artifacts / first['run_id'] / 'staged' / CREATE['path']).read_bytes() == CREATE['content'].encode()


def test_over_limit_stops_before_collecting_entire_bundle(writer, monkeypatch):
    from hermes_teammates import route_policy
    from hermes_teammates.route_policy import MAX_CODEX_PROMPT_BYTES

    writer.saved['src.py'] = b'x' * (MAX_CODEX_PROMPT_BYTES + 1)
    (writer.source / 'src.py').write_bytes(writer.saved['src.py'])
    read = route_policy.read_input
    seen = []

    def observe(path):
        seen.append(path.name)
        return read(path)

    monkeypatch.setattr(route_policy, 'read_input', observe)
    before = writer.snapshot()
    result = writer.call()
    assert result['error'] == 'invalid_scope' and '384 KiB' in result['message']
    assert 'src.py' in seen and 'spec.txt' not in seen
    assert not writer.requests and writer.snapshot() == before


@pytest.mark.parametrize('extra', [0, 1])
def test_exact_request_cap_and_utf8(writer, extra):
    from hermes_teammates.codex_writer import CodexStagedWriter
    from hermes_teammates.route_policy import MAX_CODEX_PROMPT_BYTES, MAX_PROMPT_BYTES
    from test_acp_scope import dispatch

    plan = writer.stage()
    files = {n: writer.saved[n] for n in ('spec.txt', 'src.py')}
    body = CodexStagedWriter.request_body(plan, files)
    count = len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode())
    spec = writer.source / 'spec.txt'
    writer.saved[spec.name] += b'x' * (MAX_CODEX_PROMPT_BYTES - count + extra)
    spec.write_bytes(writer.saved[spec.name])
    if extra:
        before = writer.snapshot()
        result = writer.call()
        assert result['error'] == 'invalid_scope' and result['message'] == 'Staged request must fit in 384 KiB of UTF-8 JSON.'
        assert before == writer.snapshot() and not writer.requests and not list(writer.artifacts.iterdir())
        return
    writer.edits = [dict(CREATE, content='é' * (1024 * 1024 // 2))]
    row = dispatch(writer)
    assert row['kanban_outcome'] == 'review', row
    assert (writer.artifacts / row['run_id'] / 'staged' / CREATE['path']).stat().st_size == 1024 * 1024
    sent, = writer.requests
    size = len(json.dumps(sent, ensure_ascii=False, separators=(',', ':')).encode())
    assert size == MAX_CODEX_PROMPT_BYTES and size > MAX_PROMPT_BYTES
