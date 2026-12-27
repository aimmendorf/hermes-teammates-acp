"""Supervised native chat adapters, supply policy and routing regressions."""
import json
import sys
import threading
from types import SimpleNamespace as NS

import pytest

from test_acp_codex_writer import ROLE, writer
from test_acp_scope import dispatch
from test_capability_router import (CODEX, GEMINI, PARTNERS, names, pool, role, route_call,
                                    snapshot, writer as writer_role)


@pytest.fixture(params=['google-ai-ultra', 'anthropic'])
def chat(request, writer, monkeypatch, tmp_path):
    from datetime import datetime, timezone

    writer.provider = request.param
    writer.role = writer.rig.raw['teammates'][ROLE]
    writer.role.update(route=writer.provider, model='native-model')
    writer.feed = tmp_path / 'feed.json'
    monkeypatch.setenv('PROVIDER_ROUTER_LATEST_SNAPSHOT', str(writer.feed))
    writer.data = dict(schema_version=1, observed_utc=datetime.now(timezone.utc).isoformat(),
                       paid={'anthropic': {'source': 'live', 'error': None}})
    writer.feed.write_text(json.dumps(writer.data))
    writer.closed = threading.Event()
    writer.message = NS(role='assistant', content=json.dumps(dict(summary='Updated', edits=writer.edits)))
    if writer.provider == 'anthropic':
        del writer.message.role  # Hermes AnthropicAuxiliaryClient omits this field.
    writer.receipt = NS(prompt_tokens=12, completion_tokens=9, total_tokens=21,
                        prompt_tokens_details=NS(cached_tokens=4), completion_tokens_details=NS(reasoning_tokens=3))

    def create(**body):
        writer.requests.append(body)
        writer.before_reply()
        return NS(model='native-model', choices=[NS(message=writer.message, finish_reason='stop')], usage=writer.receipt)

    def resolve(provider, *, model):
        assert provider == writer.provider and model == 'native-model'
        return NS(chat=NS(completions=NS(create=create)), close=writer.closed.set), model

    monkeypatch.setitem(sys.modules, 'agent.auxiliary_client', NS(resolve_provider_client=resolve))
    return writer


@pytest.mark.parametrize('review', [True, False])
def test_chat_publication(chat, review):
    if review:
        chat.args.pop('writable_paths')
        chat.args['teammate'] = 'native_review'
        chat.rig.raw['teammates']['native_review'] = role('native-model', chat.provider, automatic_context=True)
        chat.message.content = 'Reviewed.'
        chat.receipt = NS(input_tokens=12, output_tokens=9)
    chat.saved['spec.txt'] = b'x' * 150000
    (chat.source / 'spec.txt').write_bytes(chat.saved['spec.txt'])
    assert chat.stage()['approval'] == 'policy'
    row = dispatch(chat)
    assert row['status'] == 'succeeded' and row['kanban_outcome'] == 'review', row
    assert row['tokens_total'] == 21 and row['usage_issue'] is None and chat.closed.is_set()
    body, = chat.requests
    assert not body.get('tools') and body['timeout'] == chat.args['time_limit_seconds']
    assert 'x' * 150000 in str(body['messages'])
    if not review:
        assert row['tokens_cache_read'] == 4 and row['tokens_input'] == 8 and row['tokens_reasoning'] == 3
        assert body['response_format']['json_schema']['strict'] is True
        bundle = chat.artifacts / row['run_id']
        assert 'return 3' in (bundle / 'changes.diff').read_text()
        assert 'return 3' in (bundle / 'staged/src.py').read_text()


@pytest.mark.parametrize('bad', ['total', 'missing', 'tools', 'blank', 'json'])
def test_bad_chat_never_publishes(chat, bad):
    if bad == 'total':
        chat.receipt.total_tokens = 20
    elif bad == 'missing':
        chat.receipt = None
    elif bad == 'tools':
        chat.message.tool_calls = [NS()]
    else:
        chat.message.content = ' ' if bad == 'blank' else '{}'
    assert dispatch(chat)['status'] == 'failed'
    assert chat.closed.is_set() and not list(chat.artifacts.iterdir())


def test_chat_cancel(chat):
    entered, release = threading.Event(), threading.Event()
    chat.before_reply = lambda: (entered.set(), release.wait(10))
    run = chat.call()['run_id']
    try:
        assert entered.wait(5)
        stop = chat.tools.handler('teammate_stop', lambda: chat.rig.service)
        assert json.loads(stop({'run_id': run, 'reason': 'Stop'}, session_id='owner'))['ok']
    finally:
        release.set()
    assert chat.closed.wait(5) and not list(chat.artifacts.iterdir())


def test_opportunistic_only(chat, route_call):
    from hermes_teammates.quota_snapshot import read_snapshot

    chat.role['route'] = 'anthropic'
    def ranked():
        return names(route_call({'dev': chat.role}, 'write_small', read_snapshot()))
    assert ranked() == ['dev']
    for change in [dict(source='cooldown'), dict(source='unavailable'), dict(error='failed'),
                   dict(error='not a token'), dict(binding='exhausted'), dict(retry_after_utc='2099-01-01T00:00:00Z'),
                   'stale', 'missing']:
        if change == 'missing':
            chat.feed.unlink()
        else:
            if change == 'stale':
                chat.data['observed_utc'] = '2000-01-01T00:00:00Z'
            else:
                chat.data['paid']['anthropic'] = {'source': 'live', **change}
            chat.feed.write_text(json.dumps(chat.data))
        assert chat.call()['error'] == 'provider_unavailable'
        assert not ranked() and not chat.requests


def test_schema_fallback(chat):
    def reject_schema():
        if 'response_format' in chat.requests[-1]:
            raise TypeError("unexpected keyword 'response_format'")
    chat.before_reply = reject_schema
    assert dispatch(chat)['status'] == 'succeeded'
    assert len(chat.requests) == 2 and 'response_format' not in chat.requests[-1]


@pytest.mark.parametrize('change', [dict(route='anthropic'), dict(access='read_only'), dict(model=''),
                                    dict(staged_writer=True), dict(automatic_public=True), dict(web_research=True),
                                    dict(automatic_context=True), dict(staged_tool_writer=1),
                                    dict(toolsets=['web']), dict(reasoning_effort='high')])
def test_tool_writer_opt_in(desk, change):
    from hermes_teammates.teammates_config import parse

    dev = role('gpt-6', CODEX, 'scoped_write', staged_tool_writer=True)
    del dev['staged_writer']
    assert not parse({'teammates': {'dev': dev}})['config_errors']
    assert parse({'teammates': {'dev': {**dev, **change}}})['config_errors']


def test_interactive_codex_wins(route_call):
    dev = role('gpt-6', CODEX, 'scoped_write', staged_tool_writer=True)
    del dev['staged_writer']
    for capability in ('write_agentic', 'write_small'):
        result = route_call({'dev': dev, 'other': writer_role()}, capability,
                            snapshot({CODEX: pool(97, seconds=600000), GEMINI: pool(45, seconds=600000)}),
                            file_count=9, payload_bytes=600000)
        assert names(result) == ['dev', 'other']


def test_writer_context(route_call):
    roster = {'dev': role('gpt-6', CODEX, 'scoped_write')}
    assert names(route_call(roster, 'write_small'))
    assert not names(route_call(roster, 'write_small', context_chars=100))


def test_nullable_chat_usage(desk):
    from types import SimpleNamespace
    from hermes_teammates.context_review import _ChatUsage

    usage = dict(prompt_tokens=None, input_tokens=12, completion_tokens=None, output_tokens=9,
                 total_tokens=None, prompt_tokens_details=None, input_tokens_details={'cached_tokens': 4},
                 completion_tokens_details=SimpleNamespace(reasoning_tokens=None))
    for payload in (usage, SimpleNamespace(**usage)):
        receipt = _ChatUsage(payload).receipt()
        assert receipt['tokens_total'] == 21 and receipt['tokens_input'] == 8
        assert receipt['tokens_reasoning'] == 0 and receipt.get('usage_issue') is None


def test_routing_edges(desk):
    from hermes_teammates.capability_router import _family, _quota_factors
    from hermes_teammates.quota_snapshot import quota_for
    from hermes_teammates.teammates_config import parse
    from hermes_teammates.teammates_tools import _quota_text
    from test_capability_router import NOW, stamp

    for prefix, group in [('gemini', GEMINI), ('openai', PARTNERS), ('claude', PARTNERS)]:
        for model in (prefix + ':custom', 'vendor:' + prefix + '-v2'):
            assert _family(model) == prefix
            assert quota_for(snapshot({group: pool()}), 'agy-acp', model) != 'unknown'
    for model in ('o3:high', 'sonnet-4:thinking', 'opus:4', 'haiku:4', 'codex:fast', 'chatgpt:v1'):
        assert quota_for(snapshot({PARTNERS: pool()}), 'agy-acp', model) != 'unknown'
    for model, group in [('gemini/2.5-pro', GEMINI), ('gemini-2.5-pro:o1x', GEMINI), ('o-series:high', PARTNERS)]:
        assert quota_for(snapshot({group: pool()}), 'agy-acp', model) != 'unknown'
    assert _family('openai:claude-3') == 'claude'
    for model in ('openai/Qwen3-Coder-30B', 'gemini/gemma-3-27b-it'):
        assert quota_for(snapshot({GEMINI: pool(), PARTNERS: pool()}), 'agy-acp', model) == 'unknown'
    assert quota_for(snapshot({PARTNERS: pool()}), 'agy-acp', 'o4_mini') != 'unknown'
    assert parse({'teammates': {'a': role(capabilities=[])}})['config_errors']
    retry = '2099-01-01T00:00:00Z'
    assert retry in _quota_text({'retry_after_utc': retry})
    short = pool(20, '5h', monthly=dict(effective_pct=10, reset_utc=stamp(2500000)),
                 weekly=dict(effective_pct=80, reset_utc=stamp(600000)))
    assert _quota_factors(CODEX, short, NOW) == _quota_factors(CODEX, dict(short, binding='weekly'), NOW)
