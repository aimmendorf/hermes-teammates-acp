"""D: native search telemetry + one plugin-controlled public evidence exchange."""
import json
from pathlib import Path

import pytest
from test_acp_lane import CAPTURES, Peer
from test_acp_scope import dispatch, install


@pytest.mark.parametrize('role', ['researcher', 'researcher_backup'])
def test_public_research_admission(desk, tmp_path, role):
    from hermes_teammates.teammates_host import load_roster_file
    rows, issue, _ = load_roster_file(Path(__file__).parents[1] / 'teammates.preview.yaml')
    assert not issue
    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'web_only', peer)
    desk.rig.raw['teammates'] = rows
    desk.args.update(teammate=role, public_brief='Public RFC')
    plan = desk.stage()
    assert plan.get('tools') == ['search_web'], plan
    assert plan['web_research'] is True and plan['instructions'] == rows[role]['instructions']
    assert plan['approval'] == 'policy' and not peer.requests
    before = desk.snapshot()
    for kw in ({'context': 'PRIVATE'}, {'source_root': 'PRIVATE'}, {'read_paths': ['PRIVATE']},
               {'writable_paths': ['PRIVATE']}, {'writable_paths': []}, {'edit_plan': []},
               {'follow_up': True}, {'source_run_ids': ['PRIVATE']}, {'instructions': 'PRIVATE'},
               {'web_research': True}, {'public_brief': ' '}):
        assert not desk.call(**kw)['ok'], kw
    assert before == desk.snapshot() and not peer.requests and not desk.prompts


URL = 'https://www.rfc-editor.org/info/rfc9110'
QUERY = 'official publication HTTP Semantics'


def search(key='q', query=QUERY):
    raw = {'query': query}
    start = {'sessionUpdate': 'tool_call', 'name': 'search_web', 'args': raw, 'rawInput': raw,
                 'kind': 'search', 'toolCallId': key, 'title': 'Web', 'status': 'in_progress'}
    return [start, dict(start, sessionUpdate='tool_call_update', status='completed')]


class ResearchPeer(Peer):
    def __init__(self):
        super().__init__(json.loads(CAPTURES.read_text())['scope'])
        self.events = search()
        self.read = json.dumps({'read': [URL]})
        self.answer = 'RFC 9110 defines HTTP Semantics.\n' + URL
        self.follow = []

    def write(self, data):
        if json.loads(data).get('method') == 'session/prompt':
            second = len(self.calls('session/prompt')) % 2
            for event in self.follow if second else self.events:
                self.send(method='session/update', params={'sessionId': self.session, 'update': event})
            self.reply = self.answer if second else self.read
        super().write(data)


@pytest.fixture
def research(desk, tmp_path):
    peer = ResearchPeer()
    install(desk, tmp_path, 'web_only', peer)
    desk.rig.raw['teammates']['worker'].update(web_research=True, instructions='Use upstream evidence.')
    desk.args.update(goal='RFC title?', public_brief='HTTP standard', acceptance_check='PRIVATE checklist')
    return peer


def test_native_profile_only_search(tmp_path):
    from types import SimpleNamespace

    from hermes_teammates.win_transport import Guard, Refused
    dummy = SimpleNamespace(config=None, exe=None, env={'SystemRoot': 'unused'})
    guard = Guard(dummy, tmp_path / 'web', 'web_only', ['search_web'])
    assert b'tools: [search_web]' in guard.definition and b'staged_paths' not in guard.definition
    options = json.loads(guard.cmd(guard.parent)[2])
    assert options['useG1Credits'] is False and options['toolPermission'] == 'request-review'
    deny = {'read_url', 'execute_url', 'download_url', 'read_file', 'write_file', 'command', 'mcp', 'unsandboxed'}
    assert {k + '(*)' for k in deny} <= set(options['permissions']['deny'])
    assert not options['permissions'].get('allow') and not options['permissions'].get('ask')
    for bad in ('view_file', 'read_url_content', 'read_url', 'command', 'mcp', 'search_web'):
        with pytest.raises(Refused):
            Guard(dummy, tmp_path / bad, 'web_only', ['search_web', bad])


def test_two_turn_public_research(desk, research, monkeypatch):
    from hermes_teammates import web_guard
    calls = []

    async def request(url):
        calls.append(url)
        return None, 'RFC 9110 HTTP Semantics'
    monkeypatch.setattr(web_guard, '_get', request)
    with desk.rig.host.connection(board='check-board') as conn:
        parent = desk.rig.host.kanban.create_task(conn, title='PRIVATE parent', assignee='teammates')
        conn.execute("UPDATE tasks SET status='done',result='PRIVATE result' WHERE id=?", (parent,))
        conn.execute('INSERT INTO task_links (parent_id,child_id) VALUES (?,?)', (parent, desk.card))
        conn.commit()
        desk.rig.host.add_comment(conn, desk.card, 'author', 'PRIVATE comment')
    for extra in ({}, {'name': 'teammate_request_changes', 'feedback': 'PRIVATE revision'}):
        result = dispatch(desk, **extra)
        assert result['kanban_outcome'] == 'review' and result['summary'] == research.answer, result
        with desk.rig.store() as store:
            row = store.get(result['run_id'], 'owner')
            assert row['usage_source'] == 'final' and row['usage_issue'] is None
            assert row['tokens_total'] == 2 * research.final['totalTokens']
            assert row['tokens_input'] == 2 * research.final['inputTokens']
        first, second = [json.loads(p['prompt'][0]['text']) for p in research.calls('session/prompt')[-2:]]
        assert first == {'goal': desk.args['goal'], 'public_brief': 'HTTP standard', 'instructions': 'Use upstream evidence.'}
        assert second['pages'] == [{'url': URL, 'text': 'RFC 9110 HTTP Semantics'}]
        assert 'PRIVATE' not in json.dumps(research.requests) and 'Private title' not in json.dumps(research.requests)
        assert not list(research.stage.iterdir()) and not research.calls('session/new')[-1]['mcpServers']
    assert calls == [URL, URL] and len(research.calls('session/new')) == 2 and not desk.prompts


@pytest.mark.parametrize('change', [
    {'name': 'read_file'}, {'name': 'write_file'}, {'name': 'read_url'}, {'name': 'read_url_content'},
    {'name': 'execute_url'}, {'name': 'download_url'}, {'name': 'run_command'}, {'kind': 'execute'},
    {'name': 'mcp'}, {'name': 'search_web', 'args': {'query': 'other'}}, {'locations': [{'path': 'private'}]},
    {'rawOutput': 'unverified'}, {'content': [{'type': 'diff', 'path': 'p', 'newText': 'x'}]},
    {'status': 'pending'}, {'toolCallId': ''}, {'rawInput': {'query': QUERY, 'Path': 'x'}},
])
def test_bad_search_receipts_cannot_reach_review(desk, research, change):
    research.events[0].update(change)
    assert dispatch(desk)['kanban_outcome'] == 'blocked'
    assert len(research.calls('session/prompt')) == 1


@pytest.mark.parametrize('url', [
    'http://example.org', 'file:///Windows', 'ftp://example.org', '//example.org', 'https://localhost',
    'https://LOCALHOST.', 'https://machine', 'https://a.localhost', 'https://x.local/', 'https://node.internal',
    'https://tail.ts.net', 'https://X.Ts.NeT.', 'https://ts.net', 'https://a.lan', 'https://[::1]',
    'https://[::ffff:100.64.0.1]', 'https://[fe80::1%25eth0]', 'https://[fd7a:115c:a1e0::1]',
    'https://127.0.0.1', 'https://127.25.0.1', 'https://10.3.0.1', 'https://172.16.0.1', 'https://172.31.255.255',
    'https://192.168.0.1', 'https://169.254.169.254/latest/', 'https://100.64.0.0', 'https://100.127.255.255',
    'https://2130706433', 'https://0x7f.0.0.1', 'https://0177.1', 'https://%31%32%37.0.0.1',
    'https://***@localhost', 'https://foo@www.example.org', 'https://example.org:8443/',
    'https://node。ts。net', 'https://bad\\@example.org/', 'https://examp\nle.org', 'https://foo..org',
])
def test_bad_address_never_reaches_client(rig, url):
    from hermes_teammates.web_guard import public_url
    with pytest.raises(ValueError):
        public_url(url)


@pytest.mark.parametrize('which', ['redirect', 'overflow', 'second_invalid', 'cancelled'])
def test_preflight_before_each_get(desk, research, monkeypatch, which):
    from hermes_teammates import web_guard
    calls = []

    async def redirect(url):
        calls.append(url)
        if which == 'cancelled':
            research.guard.cancel.set()
        return ('//tail.ts.net/' if which == 'redirect' else f'/next-{len(calls)}'), None
    monkeypatch.setattr(web_guard, '_get', redirect)
    if which == 'second_invalid':
        research.read = json.dumps({'read': [URL, 'https://100.65.0.1']})
    if which == 'cancelled':
        original = web_guard.WebGuard.read

        async def capture(self, text):
            research.guard = self
            return await original(self, text)
        monkeypatch.setattr(web_guard.WebGuard, 'read', capture)
    assert dispatch(desk)['kanban_outcome'] == 'blocked'
    assert len(calls) == {'redirect': 1, 'overflow': 3, 'second_invalid': 0, 'cancelled': 1}[which]


def test_fourth_start_terminates_before_another_completion(desk, research, monkeypatch):
    from hermes_teammates import web_guard
    kills = []
    original = web_guard.WebGuard.__init__

    def capture(self, cancel, abort):
        original(self, cancel, lambda: kills.append(len(self.searches)))
    monkeypatch.setattr(web_guard.WebGuard, '__init__', capture)
    research.events = [search(str(i))[0] for i in range(4)]
    result = dispatch(desk)
    assert kills == [3] and result['kanban_outcome'] == 'blocked'
    assert not result.get('summary') and len(research.calls('session/prompt')) == 1


@pytest.mark.parametrize('path, answer, expected', [
    ('(spec)', 'The specification is final.\n{url}', 'review'),
    ('x.', 'The specification is final.\r\n{url}\n', 'review'),
    ('x', 'The specification is final.\n{url})', 'blocked'),
    ('x', 'The specification is final.\n{url}.', 'blocked'),
    ('x', 'The specification is final. <{url}>', 'blocked'),
    ('x', '<{url}>', 'blocked'),
    ('x', 'Source:\n{url}', 'blocked'),
    ('x', 'Citations:\n{url}', 'blocked'),
    ('x', 'Sources (1):\n{url}', 'blocked'),
    ('x', '**References [2]**\n{url}', 'blocked'),
    ('x', '1. Citation\n{url}', 'blocked'),
    ('x', '## Sources\n[1]\n{url}', 'blocked'),
    ('x', 'Sources agree on 3.9.\n{url}', 'review'),
    ('x', '---\n{url}', 'blocked'),
    ('x', '{url}\n{url}', 'blocked'),
    ('x', 'See [other](https://other.example.org/).\n{url}', 'blocked'),
])
def test_exact_citation_and_separate_answer(desk, research, monkeypatch, path, answer, expected):
    from hermes_teammates import web_guard
    page = URL + '/' + path

    async def request(url):
        assert url == page
        return None, 'The specification is final.'
    monkeypatch.setattr(web_guard, '_get', request)
    research.read = json.dumps({'read': [page]})
    research.answer = answer.format(url=page)
    result = dispatch(desk)
    assert result['kanban_outcome'] == expected, result


def test_public_redirect_and_citation(desk, research, monkeypatch):
    import httpx
    seen = []

    async def response(self, request):
        assert 'authorization' not in request.headers and 'cookie' not in request.headers
        seen.append(str(request.url))
        assert self._pool._network_backend._public_only
        if len(seen) == 1:
            return httpx.Response(301, headers={'location': URL, 'set-cookie': 'abc=1'}, stream=httpx.ByteStream(b''))
        return httpx.Response(200, headers={'content-type': 'text/html'},
                              stream=httpx.ByteStream(b'<script>hidden()</script><h1>HTTP Semantics</h1>'))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', response)
    start = 'https://datatracker.ietf.org/doc/rfc9110/'
    research.read = json.dumps({'read': [start]})
    result = dispatch(desk)
    assert result['kanban_outcome'] == 'review', result
    assert seen == [start, URL]
    second = research.calls('session/prompt')[1]['prompt'][0]['text']
    assert 'HTTP Semantics' in second and 'hidden()' not in second


@pytest.mark.parametrize('ip', ['127.1.2.3', '10.0.0.8', '172.21.1.1', '192.168.9.4', '169.254.169.254',
                                '100.64.0.1', '100.127.255.254', '::1', 'fd7a:115c:a1e0::1', '::ffff:100.70.0.2'])
def test_connect_time_mixed_dns_no_dial(rig, ip, monkeypatch):
    import asyncio
    import socket

    from hermes_teammates.web_guard import _get
    from httpcore._backends.auto import AutoBackend
    from utils import url_safety
    attempts = []

    def lookup(host, port):
        return [(socket.AF_INET6 if ':' in addr else socket.AF_INET, socket.SOCK_STREAM, 6, '', (addr, port))
                for addr in ('93.184.216.34', ip)]

    async def dial(self, addr, *args, **kw):
        attempts.append(addr)
        raise AssertionError('mixed DNS must fail before dialing')
    monkeypatch.setattr(url_safety, '_getaddrinfo', lookup)
    monkeypatch.setattr(url_safety, '_global_allow_private_urls', lambda: True)
    monkeypatch.setattr(AutoBackend, 'connect_tcp', dial)
    monkeypatch.setenv('HTTPS_PROXY', 'http://127.0.0.1:4321')
    with pytest.raises(url_safety.SSRFConnectionBlocked):
        asyncio.run(_get(URL))
    assert not attempts


@pytest.mark.parametrize('case', ['zero', 'pending', 'duplicate', 'changed', 'mismatch', 'malformed', 'no_usage',
                                  'empty', 'repeat', 'no_link', 'other_link', 'late', 'usage_drift', 'before_grant'])
def test_incomplete_or_untrusted_web_turn_blocked(desk, research, monkeypatch, case):
    from hermes_teammates import web_guard
    calls = []

    async def request(url):
        calls.append(url)
        return None, 'Web evidence'
    monkeypatch.setattr(web_guard, '_get', request)
    if case == 'zero':
        research.events.clear()
    if case == 'pending':
        research.events.pop()
    if case == 'duplicate':
        research.events += search()
    if case == 'changed':
        research.events[-1] = search(query='new')[1]
    if case == 'mismatch':
        research.events[-1]['toolCallId'] = 'other'
    if case == 'no_usage':
        research.final = None
    if case == 'malformed':
        research.read = 'read ' + URL
    if case == 'empty':
        research.read = '{"read":[]}'
    if case == 'repeat':
        research.read = '{"read":[],"read":["' + URL + '"]}'
    if case == 'no_link':
        research.answer = 'No evidence.'
    if case == 'other_link':
        research.answer += '\nhttps://other.example.org/'
    if case == 'late':
        research.follow = search(key='late')
    if case == 'usage_drift':
        assert research.final is not None
        research.final['totalTokens'] += 1
    if case == 'before_grant':
        write = research.write

        def send(data):
            if json.loads(data).get('method') == 'session/prompt':
                research.send(id='x', method='session/request_permission',
                              params={'sessionId': research.session, 'toolCall': search()[0],
                                      'options': [{'kind': 'allow_once', 'name': 'allow', 'optionId': 'yes'}]})
            write(data)
        research.write = send
    result = dispatch(desk)
    assert result['kanban_outcome'] == 'blocked' and not result.get('summary')
    assert calls == ([URL] if case in ('no_link', 'other_link', 'late') else [])


def test_concurrent_searches_charge_starts_not_finishes(desk, research, monkeypatch):
    from hermes_teammates import web_guard
    starts, ends = zip(*(search(str(i)) for i in range(3)))
    research.events = list(starts) + list(reversed(ends))

    async def request(url):
        return None, 'Public document'
    monkeypatch.setattr(web_guard, '_get', request)
    assert dispatch(desk)['kanban_outcome'] == 'review'


def test_no_guard_backend_no_paid_turn(desk, research, monkeypatch):
    from utils import url_safety

    monkeypatch.delattr(url_safety, '_install_ssrf_guard_on_client')
    before = desk.snapshot()
    assert not desk.call()['ok']
    assert not research.requests and desk.snapshot() == before


@pytest.mark.parametrize('change', [{'access': 'read_only'}, {'route': 'openai-codex'},
                                    {'instructions': ''}, {'web_research': 1}])
def test_research_opt_in_not_transferable(desk, research, change):
    desk.rig.raw['teammates']['worker'].update(change)
    before = desk.snapshot()
    assert not desk.call()['ok']
    assert not research.requests and desk.snapshot() == before
