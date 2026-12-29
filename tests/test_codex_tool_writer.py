"""Exercise the staged function loop through the supervised handler, without a network."""
import json
import sys

import pytest

from test_acp_codex_writer import CREATE, ROLE, writer
from test_acp_scope import dispatch


def call(name, **args):
    return {'type': 'function_call', 'name': name, 'arguments': json.dumps(args), 'status': 'completed'}


def view(path='src.py', **bounds):
    return call('view_file', path=path, **bounds)


def edit(path='src.py', target='return 1', replacement='return 3'):
    return call('edit_file', path=path, target=target, replacement=replacement)


def create(path=CREATE['path']):
    return call('write_file', path=path, content=CREATE['content'])


DONE = {'type': 'message', 'role': 'assistant', 'status': 'completed',
        'content': [{'type': 'output_text', 'text': 'Updated result.', 'annotations': []}]}


@pytest.fixture
def tools(writer, monkeypatch):
    import httpx
    import openai
    from hermes_teammates.codex_tool_writer import CodexStagedToolWriter

    role = writer.rig.raw['teammates'][ROLE]
    role.pop('staged_writer', None)
    role['staged_tool_writer'] = True
    assert isinstance(writer.rig.host.tool_writer, CodexStagedToolWriter)
    writer.turns = [[view('spec.txt')], [edit(), create()], [DONE]]
    writer.headers = []

    def receive(request):
        index = len(writer.requests)
        writer.requests.append(json.loads(request.content))
        writer.headers.append(request.headers)
        writer.before_reply()
        items = []
        for i, item in enumerate(writer.turns[index]):
            key = f'{index}_{i}'
            item = dict(item, id='item_' + key)
            if item['type'] == 'function_call':
                item.setdefault('call_id', 'call_' + key)
            items.append(item)
        response = dict(id=f'resp_{index}', object='response', model=writer.model, created_at=1,
                        status='completed', usage=writer.usage, output=items if index else None)
        events = [dict(type='response.output_item.done', output_index=i, item=item)
                  for i, item in enumerate(items)]
        events.append(dict(type='response.completed', response=response))
        data = ''.join('event: ' + e['type'] + '\ndata: ' + json.dumps(dict(e, sequence_number=i)) + '\n\n'
                       for i, e in enumerate(events))
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=data)

    def resolve(provider, *, model, raw_codex):
        assert provider == 'openai-codex' and raw_codex and model == role['model']
        return openai.OpenAI(api_key='fixture', base_url='https://fixture.invalid',
                             http_client=httpx.Client(transport=httpx.MockTransport(receive))), model

    monkeypatch.setattr(sys.modules['agent.auxiliary_client'], 'resolve_provider_client', resolve)
    return writer


def outputs(body):
    return [json.loads(item['output']) for item in body['input'] if item.get('type') == 'function_call_output']


def test_staged_tool_review(tools):
    spec = (b'expected result: 3\n' + b'x' * 99 + b'\n') * 4000
    tools.saved['spec.txt'] = spec
    (tools.source / 'spec.txt').write_bytes(spec)
    tools.turns[0].append(view())
    row = dispatch(tools)
    assert row['status'] == 'succeeded' and row['kanban_outcome'] == 'review', row
    assert [row[k] for k in ('tokens_input', 'tokens_output', 'tokens_cache_read', 'tokens_reasoning',
                              'tokens_total')] == [24, 27, 12, 9, 63]
    assert row['usage_issue'] is None
    first, second, last = tools.requests
    for body in tools.requests:
        assert body['stream'] and body['store'] is False and 'previous_response_id' not in body
        assert all(t['type'] == 'function' for t in body['tools'])
        assert 'UNLISTED' not in str(body) and str(tools.source) not in str(body)
    assert {t['name'] for t in first['tools']} == {'view_file', 'search_file', 'edit_file', 'write_file'}
    assert all(not ({'oneOf', 'anyOf', 'not'} & t['parameters'].keys()) for t in first['tools'])
    assert first['tools'] == second['tools'] == last['tools']
    key = first['prompt_cache_key']
    assert key.isascii() and 0 < len(key) <= 64
    assert all(body['prompt_cache_key'] == key for body in tools.requests)
    assert len(tools.headers) == len(tools.requests)
    for headers, body in zip(tools.headers, tools.requests):
        assert headers['session_id'] == row['run_id'] and headers['x-client-request-id'] == key
        assert body['model'] == 'gpt-6.3-astra' and 'instructions' not in body
        developer = body['input'][0]
        assert developer == first['input'][0] and developer['type'] == 'message'
        assert developer['role'] == 'developer' and body['input'][1]['role'] == 'user'
        part, = developer['content']
        assert part['type'] == 'input_text' and 'Use only the supplied staged functions' in part['text']
    brief = json.loads(first['input'][1]['content'])
    assert 'files' not in brief and brief['new_paths'] == [CREATE['path']]
    assert brief['file_manifest'] == {p: dict(lines=len(tools.saved[p].splitlines()), bytes=len(tools.saved[p]))
                                      for p in ('spec.txt', 'src.py')}
    assert 'expected result' not in str(first)
    page, src = outputs(second)
    assert page['total_lines'] == 8000
    assert page['content'].startswith('expected result') and len(page['content'].encode()) <= 32768
    assert page['next_line'] <= 401 and src['content'] == tools.saved['src.py'].decode()
    assert last['input'][:len(second['input'])] == second['input']
    assert len(outputs(last)) == 4
    bundle = tools.artifacts / row['run_id']
    diff = (bundle / 'changes.diff').read_bytes()
    assert b'--- /dev/null' in diff and b'+    return 3' in diff
    assert (bundle / 'staged/src.py').read_bytes() == tools.saved['src.py'].replace(b'1', b'3')
    assert (bundle / 'staged' / CREATE['path']).read_bytes() == CREATE['content'].encode()
    assert not (bundle / 'staged/spec.txt').exists() and 'Updated result.' in row['summary']
    # The shared writer fixture also checks every live file and the absent directory on teardown.


def test_legacy_instructions(tools):
    tools.rig.raw['teammates'][ROLE]['model'] = tools.model = 'gpt-5.4'
    assert dispatch(tools)['status'] == 'succeeded'
    for body in tools.requests:
        assert 'Use only the supplied staged functions' in body['instructions']
        assert body['input'][0]['role'] == 'user'


def test_search_file(tools):
    data = ('a.b\nAxB\na.b\n' + ('界' * 300 + '\n') * 60).encode()
    tools.saved['spec.txt'] = data
    (tools.source / 'spec.txt').write_bytes(data)

    def search(query, **options):
        return call('search_file', path='spec.txt', query=query, **options)

    tools.turns = [[search('a.b'), search('^a.b$', regex=True, case_sensitive=False, start_line=2, end_line=3,
                                         max_matches=1), search('界', max_matches=50), search('.', regex=True),
                    search('[', regex=True), search(''), search('x' * 257), search('a', max_matches=True)],
                   [edit()], [DONE]]
    assert dispatch(tools)['status'] == 'succeeded'
    literal, pattern, wide, default, *errors = outputs(tools.requests[1])
    assert literal == dict(matches=[dict(line=i, text='a.b') for i in (1, 3)], total_matches=2,
                           truncated=False, total_lines=63)
    assert pattern == dict(matches=[dict(line=2, text='AxB')], total_matches=2, truncated=True, total_lines=63)
    assert wide['total_matches'] == 60 and wide['truncated'] and wide['matches']
    assert len(json.dumps(wide['matches'], ensure_ascii=False).encode()) <= 16384
    assert all(len(row['text']) <= 240 for row in wide['matches'])
    assert default['total_matches'] == 63 and len(default['matches']) <= 30
    assert all('error' in result for result in errors)


def test_search_denials_share_view_budget(tools):
    bad = [dict(path='../src.py'), dict(path=CREATE['path']), dict(start_line=True), dict(end_line=9999),
           dict(start_line=2, end_line=1)]
    tools.turns = [[call('search_file', **dict({'path': 'src.py', 'query': 'x'}, **args)) for args in bad],
                   [view('unlisted')], [DONE]]
    assert dispatch(tools)['status'] == 'failed' and len(tools.requests) == 2
    assert all('error' in result for result in outputs(tools.requests[1]))


def test_multibyte_read_bound(tools):
    tools.saved['spec.txt'] = ('界' * 20000).encode()
    (tools.source / 'spec.txt').write_bytes(tools.saved['spec.txt'])
    tools.turns = [[view('spec.txt')], [edit()], [DONE]]
    assert dispatch(tools)['status'] == 'succeeded'
    result = outputs(tools.requests[1])[0]
    assert result['truncated'] and 0 < len(result['content'].encode()) <= 32768
    assert tools.saved['spec.txt'].startswith(result['content'].encode())


def test_denied_reads_and_pagination(tools):
    tools.saved['spec.txt'] = b'line\n' * 500
    (tools.source / 'spec.txt').write_bytes(tools.saved['spec.txt'])
    tools.turns = [[view('unlisted'), view('./src.py'), view(CREATE['path']), view(start_line=0),
                    view(start_line=2, end_line=1), view('spec.txt')], [view('spec.txt', start_line=401), edit()], [DONE]]
    assert dispatch(tools)['status'] == 'succeeded'
    results = outputs(tools.requests[1])
    assert all('error' in result for result in results[:5])
    assert results[-1]['next_line'] == 401 and results[-1]['content'] == 'line\n' * 400
    assert outputs(tools.requests[2])[-2]['content'] == 'line\n' * 100


HUNK = dict(target='return 1', replacement='return 2')


def batch(*edits):
    return call('edit_file', path='src.py', edits=edits)


def test_ordered_batch(tools):
    tools.turns = [[batch(HUNK, dict(target='return 2', replacement='return 4'))], [DONE]]
    row = dispatch(tools)
    assert row['status'] == 'succeeded'
    assert outputs(tools.requests[1]) == [{'ok': True}]
    staged = tools.artifacts / row['run_id'] / 'staged/src.py'
    assert staged.read_bytes() == tools.saved['src.py'].replace(b'1', b'4')


def test_batch_rollback_and_recovery(tools):
    tools.turns = [[batch(HUNK, dict(HUNK, target='missing')), view()], [edit(target='aa')], [edit()], [DONE]]
    row = dispatch(tools)
    assert row['status'] == 'succeeded'
    miss, source, ambiguous, success = outputs(tools.requests[-1])
    assert 'not found' in miss['error'] and miss['errors_remaining'] == 4
    assert source['content'].encode() == tools.saved['src.py']
    assert 'ambiguous' in ambiguous['error'] and ambiguous['errors_remaining'] == 3
    assert success == {'ok': True}


def test_sixth_miss_refused(tools):
    tools.turns = [[edit(), *[edit(target='missing')] * 5], [edit(target='aa')], [DONE]]
    row = dispatch(tools)
    assert row['status'] == 'failed' and not list(tools.artifacts.iterdir())
    assert len(tools.requests) == 2 and outputs(tools.requests[1])[-1]['errors_remaining'] == 0
    assert 'Too many failed staged edits' in row['error']


@pytest.mark.parametrize('turns,calls', [(29, 30), (1, 88)])
def test_budget_warning(tools, turns, calls):
    tools.turns = [[view()]] * (turns - 1) + [[view()] * (calls - turns) + [edit()], [DONE]]
    assert dispatch(tools)['status'] == 'succeeded'
    results = outputs(tools.requests[-1])
    assert all('budget_warning' not in result for result in results[:-1])
    warning = results[-1]['budget_warning']
    assert f'{32 - turns} turns' in warning and f'{96 - calls} calls' in warning
    assert 'without tool calls' in warning


@pytest.mark.parametrize('bad', [edit('spec.txt'), edit('../src.py'), edit(CREATE['path']),
                                 create('unlisted'), create('src.py'), create('spec.txt'),
                                 edit(target=''), edit(target='return 3'), edit(target=1), edit(replacement='\0'),
                                 batch(), batch(*[HUNK] * 33), batch(None), batch(dict(HUNK, extra=True)),
                                 batch(dict(HUNK, target='missing'), dict(HUNK, replacement=None)),
                                 call('edit_file', path='src.py', edits=[HUNK], **HUNK),
                                 call('edit_file', path='src.py', edits=HUNK),
                                 call('write_file', path=CREATE['path'], content='x', overwrite=True),
                                 call('shell', command='never'), {'type': 'web_search_call', 'status': 'completed'}])
def test_forbidden_tail_never_publishes(tools, bad):
    tools.turns = [[edit(), bad], [DONE]]
    row = dispatch(tools)
    assert row['status'] == 'failed' and len(tools.requests) == 1
    assert not list(tools.artifacts.iterdir())


@pytest.mark.parametrize('case', ['overwrite', 'denied', 'turns', 'calls', 'usage', 'net-zero', 'empty', 'duplicate'])
def test_loop_refusals(tools, case):
    expected = 1
    if case == 'overwrite':
        tools.turns = [[create(), create()]]
    elif case == 'denied':
        tools.turns = [[view('unlisted')] * 5, [view(), view('unlisted')], [DONE]]
        expected = 2
    elif case == 'turns':
        tools.turns = [[edit()]] + [[view()]] * 31 + [[DONE]]
        expected = 32
    elif case == 'calls':
        tools.turns = [[edit()] + [view()] * 95, [view()], [DONE]]
        expected = 2
    elif case == 'usage':
        tools.usage['total_tokens'] += 1
    elif case == 'net-zero':
        tools.turns = [[edit(), edit(target='return 3', replacement='return 1')], [DONE]]
        expected = 2
    elif case == 'empty':
        tools.turns = [[edit()], [dict(DONE, content=[])]]
        expected = 2
    else:
        tools.turns = [[dict(view(), call_id='same'), dict(edit(), call_id='same')]]
    row = dispatch(tools)
    assert row['status'] == 'failed' and row['kanban_outcome'] == 'blocked', row
    assert len(tools.requests) == expected and not list(tools.artifacts.iterdir())