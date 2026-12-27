"""Capability recommendations use only supplied roster, snapshot and metrics."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from math import log10

import pytest


pytestmark = pytest.mark.usefixtures('desk')
NOW = datetime(2026, 5, 10, 12, tzinfo=timezone.utc)
AGY = 'agy-acp'
CODEX = 'openai-codex'
LOCAL = 'bifrost-local'
FREE = 'bifrost-free'
GEMINI = 'agy:Gemini Models'
PARTNERS = 'agy:Claude and GPT models'


def stamp(seconds):
    return (NOW + timedelta(seconds=seconds)).isoformat().replace('+00:00', 'Z')


def role(model='gemini-3-pro', route=AGY, access='read_only', **extra):
    row = dict(model=model, route=route, access=access)
    if route == LOCAL:
        row['staged_writer' if access == 'scoped_write' else 'automatic_context'] = True
    elif route == FREE:
        row['automatic_public'] = True
    elif route == CODEX and access == 'scoped_write':
        row['staged_writer'] = True
    row.update(extra)
    return row


def writer(model='gemini-3-pro', route=AGY, **extra):
    return role(model, route, 'scoped_write', **extra)


def pool(pct=80, window='weekly', seconds=None, **extra):
    bucket = {'effective_pct': pct, 'reset_utc': stamp(seconds) if seconds is not None else None}
    return {'binding': window, window: bucket, 'phantom_5h_pct': 0, **extra}


def snapshot(paid=None, **extra):
    return {'age_seconds': 17, 'stale': False, 'paid': paid or {}, **extra}


def names(result):
    return [row['teammate'] for row in result['ranked']]


def reasons(result):
    return {row['teammate']: row['reason'] for row in result['excluded']}


@pytest.fixture
def route_call(desk):
    from hermes_teammates.capability_router import recommend
    from hermes_teammates.teammates_config import parse

    def run(roster, capability='review_blind', snap=None, metrics=None, **kwargs):
        config = parse({'teammates': roster})
        return recommend(config, snap, metrics or {}, now=NOW, capability=capability, **kwargs)

    return run


def test_tagged_family_and_pool(route_call):
    assert reasons(route_call({'a': role('org/coder:2'), 'b': role('other:1')},
                              writer_model='org/coder:1')) == {'a': 'same_family_as_writer'}
    assert reasons(route_call({'a': role('google/gemini-3:high')},
                              snap=snapshot({GEMINI: {'source': 'cooldown'}}))) == {'a': 'cooldown'}


def test_unbound_reserve(route_call):
    snap = snapshot({GEMINI: {'weekly': {'effective_pct': 80}, '5h': {'effective_pct': 0}}})
    assert reasons(route_call({'a': role()}, snap=snap)) == {'a': 'reserve_floor'}


def test_unbound_pace_and_namespaced_pool_gates(route_call):
    snap = snapshot({GEMINI: {'weekly': pool(54, seconds=604800)['weekly']},
                     PARTNERS: {'source': 'cooldown'}})
    result = route_call({'a': role('google/gemini-3'), 'b': role('openai/o3')}, snap=snap)
    assert reasons(result) == {'b': 'cooldown'}
    assert result['recommended']['breakdown']['pace_ratio'] == 0.54
    assert reasons(route_call({'c': role('custom', CODEX)}, writer_family='openai')) == {
        'c': 'same_family_as_writer'}


def test_invalid_roles_and_access_are_hard_gates(route_call):
    result = route_call({'bad': role(model=''), 'bad_name!': role(),
                         'writer': writer(capabilities=['review_blind']),
                         'public': role('qwen', FREE, 'public_only'), 'reader': role()})
    assert names(result) == ['reader']
    assert reasons(result) == {'bad': 'invalid_role', 'bad_name!': 'invalid_role',
                               'public': 'access_mismatch', 'writer': 'access_mismatch'}
    assert [r['teammate'] for r in result['excluded']] == sorted(reasons(result))
    assert all(set(r) == {'teammate', 'route', 'model', 'reason'} for r in result['excluded'])


@pytest.mark.parametrize('capability,expected', [
    ('review_blind', ['general', 'reviewer_one']),
    ('test_design', ['general', 'tester']),
    ('architect', ['architect_primary', 'general']),
    ('debug', ['debugger_backup', 'debugger', 'general']),
])
def test_reader_specialization_is_eligibility_not_score(route_call, capability, expected):
    roster = {name: role() for name in ('reviewer_one', 'tester', 'architect_primary',
                                       'debugger', 'debugger_backup', 'general', 'researcher')}
    result = route_call(roster, capability, top_k=20)
    assert names(result) == sorted(expected)
    assert reasons(result) == {n: 'capability_mismatch' for n in roster.keys() - set(expected)}
    assert len({r['score'] for r in result['ranked']}) == 1


def test_tester_prefix_routes_to_test_design_without_writer(route_call):
    roster = {'tester_one': role(), 'reviewer': role()}
    assert reasons(route_call(roster)) == {'tester_one': 'capability_mismatch'}
    assert route_call(roster, 'test_design')['recommended']['teammate'] == 'tester_one'


def test_public_research_requires_public_access(route_call):
    roster = {'web': role(access='web_only', web_research=True, instructions='Public only'),
              'cloud': role('qwen', FREE, 'public_only'), 'researcher': role(), 'dev': writer()}
    result = route_call(roster, 'research_public')
    assert names(result) == ['cloud', 'web']
    assert reasons(result) == {'dev': 'access_mismatch', 'researcher': 'access_mismatch'}
    assert not route_call({'web': roster['web']}, 'debug')['ranked']


def test_explicit_capabilities_replace_name_defaults(route_call):
    roster = {'reviewer': role(capabilities=['debug']), 'researcher': role(capabilities=['debug']),
              'general': role(capabilities=['architect']), 'writer': writer(capabilities=['debug'])}
    result = route_call(roster, 'debug')
    assert names(result) == ['researcher', 'reviewer']
    assert reasons(result) == {'general': 'capability_mismatch', 'writer': 'access_mismatch'}
    assert reasons(route_call(roster))['reviewer'] == 'capability_mismatch'


def test_writers_small_agentic_and_interactive_boundary(route_call):
    roster = {'developer_routine': writer(), 'developer_complex': writer(),
              'staged': writer('gpt-5', CODEX), 'local': writer('qwen', LOCAL),
              'developer_routine_tagged': writer(capabilities=['write_agentic'])}
    small = route_call(roster, 'write_small', top_k=10)
    assert names(small) == ['developer_complex', 'developer_routine', 'local', 'staged']
    assert reasons(small) == {'developer_routine_tagged': 'capability_mismatch'}
    for count in (None, 3):
        result = route_call(roster, 'write_agentic', file_count=count, top_k=10)
        assert names(result) == ['developer_complex', 'developer_routine_tagged', 'local', 'staged']
        assert reasons(result) == {'developer_routine': 'capability_mismatch'}
    roster['staged']['capabilities'] = ['write_agentic']
    result = route_call(roster, 'write_agentic', file_count=4)
    assert names(result) == ['developer_complex', 'developer_routine_tagged']
    assert reasons(result) == {'developer_routine': 'capability_mismatch',
                               'local': 'requires_interactive', 'staged': 'requires_interactive'}


@pytest.mark.parametrize('candidate,capability,kib', [
    (role('gpt-5', CODEX), 'review_blind', 384),
    (writer('gpt-5', CODEX), 'write_small', 384),
    (role('llama', LOCAL), 'review_blind', 128),
    (writer('qwen', LOCAL), 'write_small', 128),
    (role('gemma', FREE, 'public_only'), 'research_public', 128),
])
def test_payload_limits_are_inclusive(route_call, candidate, capability, kib):
    roster = {'candidate': candidate}
    assert names(route_call(roster, capability, payload_bytes=kib * 1024)) == ['candidate']
    result = route_call(roster, capability, payload_bytes=kib * 1024 + 1)
    assert reasons(result) == {'candidate': 'payload_too_large'}
    assert result['recommended'] is None and result['ranked'] == []


def test_context_and_payload_limits_are_route_specific(route_call):
    from hermes_teammates.teammates_consent import MAX_CONTEXT_CHARS

    roster = {'agy': role(), 'codex': role('gpt-5', CODEX)}
    assert names(route_call(roster, context_chars=MAX_CONTEXT_CHARS)) == ['agy', 'codex']
    result = route_call(roster, context_chars=MAX_CONTEXT_CHARS + 1)
    assert not names(result)
    assert reasons(result) == {name: 'context_too_large' for name in roster}
    assert names(route_call(roster, payload_bytes=999999)) == ['agy']


@pytest.mark.parametrize('source', [
    {'writer_teammate': 'dev'}, {'writer_model': 'google/gemini-2.5-flash'},
    {'writer_family': 'Gemini'},
])
@pytest.mark.parametrize('capability,reader', [('review_blind', 'reviewer'), ('test_design', 'tester')])
def test_reader_isolates_each_writer_source(route_call, source, capability, reader):
    roster = {'dev': writer(), reader: role('vendor/GEMINI-3-Pro'),
              'general': role('claude-sonnet-4')}
    result = route_call(roster, capability, **source)
    assert names(result) == ['general']
    assert reasons(result)[reader] == 'same_family_as_writer'
    assert result['recommended']['family'] == 'claude'


@pytest.mark.parametrize('capability', ['review_blind', 'test_design'])
def test_family_fallback(route_call, capability):
    roster = {'a': role(), 'b': role(), 'cross': role('gpt-5', CODEX)}
    opts = dict(capability=capability, writer_family='gemini', top_k=1)
    strict = route_call(roster, **opts)
    assert strict['same_family_fallback'] is False and reasons(strict)['a'] == 'same_family_as_writer'
    opts['allow_same_family_fallback'] = True
    result = route_call(roster, **opts)
    assert names(result) == ['cross'] and result['same_family_fallback'] is False
    result = route_call(roster, snap=snapshot({CODEX: pool(10)}), **opts)
    assert names(result) == ['a'] and reasons(result) == {'cross': 'reserve_floor'}
    assert result['same_family_fallback'] is True and result['recommended']['same_family_fallback'] is True
    for gate, quota in [('cooldown', pool(source='cooldown')), ('retry_after', pool(retry_after_utc=stamp(60))),
                        ('reserve_floor', pool(5))]:
        result = route_call(roster, snap=snapshot({CODEX: pool(10), GEMINI: quota}), **opts)
        assert not result['ranked'] and result['same_family_fallback'] is False
        assert reasons(result) == {'a': gate, 'b': gate, 'cross': 'reserve_floor'}


def test_writer_hints_only_affect_blind_review_and_test_design(route_call):
    roster = {'dev': writer('claude-opus-4'), 'a': role('claude-sonnet'),
              'b': role('openai/o3-mini'), 'c': role('gemini-3'), 'd': role('qwen3')}
    hints = dict(writer_teammate='dev', writer_family='GPT', writer_model='google/gemini-2')
    for capability in ('review_blind', 'test_design'):
        result = route_call(roster, capability, **hints)
        assert names(result) == ['d']
        assert all(reasons(result)[n] == 'same_family_as_writer' for n in 'abc')
    for capability in ('debug', 'architect'):
        assert names(route_call(roster, capability, top_k=10, **hints)) == list('abcd')


@pytest.mark.parametrize('model,hint,family', [
    ('openai/gpt-5-codex', 'o1-preview', 'openai'),
    ('gateway:openai/o4-mini', 'GPT-4.1', 'openai'),
    ('anthropic/claude-3-5-sonnet', 'Claude', 'claude'),
    ('google/gemini-2.5-pro', 'gemini', 'gemini'),
    ('Qwen/Qwen3-Coder-30B', 'qwen2.5', 'qwen'),
    ('meta-llama/Llama-3.3-70B', 'llama', 'llama'),
    ('google/gemma-3-27b-it', 'gemma', 'gemma'),
    ('deepseek-ai/DeepSeek-R1', 'deepseek-v3', 'deepseek'),
])
def test_family_aliases_and_namespaces(route_call, model, hint, family):
    roster = {'reader': role(model)}
    assert route_call(roster)['recommended']['family'] == family
    assert reasons(route_call(roster, writer_family=hint)) == {'reader': 'same_family_as_writer'}


def test_unresolved_writer_is_not_silently_ignored(route_call):
    for roster in ({'r': role()}, {'r': role(), 'dev': writer('')}):
        with pytest.raises(ValueError, match='writer_teammate'):
            route_call(roster, writer_teammate='dev', writer_family='claude')


@pytest.mark.parametrize('changes,reason', [
    ({'source': 'cooldown'}, 'cooldown'),
    ({'retry_after_utc': stamp(1)}, 'retry_after'),
    ({'error': 'provider_unavailable'}, 'quota_error'),
    ({'binding': 'exhausted'}, 'exhausted'),
    ({'weekly': {'effective_pct': 10}}, 'reserve_floor'),
    ({'weekly': {'effective_pct': 0}}, 'reserve_floor'),
    ({'binding': '5h', '5h': {'effective_pct': 9}}, 'reserve_floor'),
])
def test_paid_hard_gates(route_call, changes, reason):
    result = route_call({'reader': role()}, snap=snapshot({GEMINI: {**pool(), **changes}}))
    assert result['ok'] is True and result['recommended'] is None
    assert reasons(result) == {'reader': reason}


def test_reserve_applies_to_binding_only_and_retry_boundary(route_call):
    info = pool(20, retry_after_utc=stamp(0), **{'5h': {'effective_pct': 2}})
    snap = snapshot({GEMINI: info})
    assert names(route_call({'r': role()}, snap=snap, reserve_floor_pct=19)) == ['r']
    assert reasons(route_call({'r': role()}, snap=snap, reserve_floor_pct=20)) == {'r': 'reserve_floor'}


@pytest.mark.parametrize('gateway', [None, 'offline', 'degraded'])
def test_bifrost_needs_online_gateway(route_call, gateway):
    snap = snapshot(**({'gateway': gateway} if gateway else {}))
    for candidate, cap in ((role('qwen', LOCAL), 'review_blind'),
                           (role('gemma', FREE, 'public_only'), 'research_public')):
        assert reasons(route_call({'r': candidate}, cap, snap)) == {'r': 'gateway_offline'}


def test_local_pause_and_healthy_bifrost_scores(route_call):
    snap = snapshot(gateway='online', llama_swap={'status': 'online', 'paused': True},
                    **{'free-cloud': {'request_max_limit': 20, 'request_reset_duration': '1h'}})
    local = {'r': role('qwen3', LOCAL)}
    assert reasons(route_call(local, snap=snap)) == {'r': 'gpu_paused'}
    snap['llama_swap']['paused'] = False
    row = route_call(local, snap=snap)['recommended']
    assert not row['quota_unknown']
    assert row['breakdown']['pace_ratio'] == row['breakdown']['harvest_bonus'] == 1
    row = route_call({'cloud': role('gemma', FREE, 'public_only')}, 'research_public', snap)['recommended']
    assert not row['quota_unknown']
    assert row['breakdown']['pace_ratio'] == 1.1
    assert row['breakdown']['harvest_bonus'] == 1.15
    assert row['quota']['gateway'] == 'online'


@pytest.mark.parametrize('snap', [None, snapshot(stale=True, age_seconds=900, gateway='offline',
                                               paid={GEMINI: pool(0, source='cooldown')}),
                                  snapshot(gateway='online'),
                                  snapshot({GEMINI: {'binding': 'monthly', '5h': {'effective_pct': 90,
                                                                               'reset_utc': stamp(100)}}},
                                           gateway='online')])
def test_unknown_quota_is_neutral_and_stale_gates_are_ignored(route_call, snap):
    result = route_call({'a': role(), 'b': role('qwen', LOCAL)}, snap=snap)
    assert names(result) == ['a', 'b']
    assert result['snapshot_stale'] is (snap is None or snap['stale'])
    assert result['snapshot_age_seconds'] == (snap['age_seconds'] if snap else None)
    for row in result['ranked']:
        assert row['quota_unknown'] is True
        assert row['breakdown']['pace_ratio'] == 0.75
        assert row['breakdown']['harvest_bonus'] == 1
        if not snap or snap['stale']:
            assert row['quota'] == 'unknown'


@pytest.mark.parametrize('window,cycle', [('weekly', 604800), ('monthly', 2592000)])
def test_paid_pace_and_ranking(route_call, window, cycle):
    snap = snapshot({GEMINI: pool(86.5, window, cycle / 2), PARTNERS: pool(54, window, cycle / 2)})
    result = route_call({'alpha': role('claude-4'), 'zulu': role()}, snap=snap)
    assert names(result) == ['zulu', 'alpha']
    assert [r['breakdown']['pace_ratio'] for r in result['ranked']] == pytest.approx([1.73, 1.08])
    assert result['snapshot_age_seconds'] == 17 and result['snapshot_stale'] is False
    assert result['recommended']['quota'] == dict(snap['paid'][GEMINI], age_seconds=17, stale=False)


@pytest.mark.parametrize('pct,seconds,expected', [(11, 604800, .25), (20, 1209600, .25),
                                                  (90, -5, 2.5), (90, 0, 2.5), (54, None, 1)])
def test_pace_clamps_and_no_reset(route_call, pct, seconds, expected):
    row = route_call({'r': role('gpt-5', CODEX)}, snap=snapshot({CODEX: pool(pct, seconds=seconds)}))['recommended']
    assert row['quota_unknown'] is False
    assert row['breakdown']['pace_ratio'] == expected


@pytest.mark.parametrize('short,reset,phantom,long_pct,bonus', [
    (26, 7199, 0, 30, 1.35), (26, 7200, 0, 95, 1.15), (26, 7200, 0, 94, 1),
    (25, 100, 0, 99, 1), (80, 100, .01, 99, 1), (80, 9000, 2, 99, 1),
    (80, 0, 0, 30, 1), (80, -10, 0, 95, 1.15), (80, 9000, 0, 95, 1.15),
])
def test_harvest_thresholds_and_phantom_veto(route_call, short, reset, phantom, long_pct, bonus):
    info = pool(long_pct, seconds=604800, phantom_5h_pct=phantom,
                **{'5h': {'effective_pct': short, 'reset_utc': stamp(reset)}})
    row = route_call({'r': role()}, snap=snapshot({GEMINI: info}))['recommended']
    assert row['breakdown']['harvest_bonus'] == bonus
    assert row['score'] == round(long_pct / 100 * bonus * (.8 ** 2 / 5) * 100, 4)


def test_small_write_rewards_reliability_then_token_efficiency(route_call):
    roster = {'focused': writer('gpt-6', CODEX), 'loop': writer('claude-opus'), 'cheap': writer()}
    metrics = {(name, roster[name]['route'], roster[name]['model']):
               dict(total=100, succeeded=passed, median_tokens=tokens)
               for name, passed, tokens in [('focused', 90, 50000), ('loop', 90, 2000000),
                                            ('cheap', 20, 20000)]}
    snap = snapshot({key: pool() for key in (CODEX, PARTNERS, GEMINI)})
    assert names(route_call(roster, 'write_small', snap, metrics)) == ['focused', 'loop', 'cheap']


def test_metrics_are_keyed_by_teammate_route_and_model(route_call):
    roster = {name: role() for name in ('cheap', 'efficient', 'expensive')}
    metrics = {(name, AGY, 'gemini-3-pro'): dict(total=100, succeeded=success, median_tokens=tokens)
               for name, success, tokens in [('cheap', 20, 50), ('efficient', 90, 50000),
                                             ('expensive', 90, 2000000)]}
    metrics['efficient', CODEX, 'gemini-3-pro'] = dict(total=1000, succeeded=0, median_tokens=1)
    metrics['efficient', AGY, 'old-model'] = dict(total=1000, succeeded=0, median_tokens=1)
    result = route_call(roster, metrics=metrics)
    assert names(result) == ['efficient', 'expensive', 'cheap']
    row = result['recommended']
    b = row['breakdown']
    assert b['runs_observed'] == 100 and b['median_tokens'] == 50000
    assert b['pass_rate'] == pytest.approx(94 / 105)
    assert b['efficiency'] == pytest.approx((94 / 105) ** 2 / log10(50000))
    assert row['score'] == round(.75 * b['efficiency'] * 100, 4)
    assert result['ranked'][-1]['breakdown']['median_tokens'] == 10000


def test_missing_metrics_and_missing_median_use_priors(route_call):
    metrics = {('b', AGY, 'gemini-3-pro'): dict(total=5, succeeded=4, median_tokens=None)}
    result = route_call({'b': role(), 'a': role()}, metrics=metrics)
    assert names(result) == ['a', 'b']
    for row in result['ranked']:
        b = row['breakdown']
        assert b['pass_rate'] == .8 and b['median_tokens'] == 100000
        assert b['efficiency'] == pytest.approx(.8 ** 2 / 5)
        assert row['score'] == 9.6
    assert result['recommended']['breakdown']['runs_observed'] == 0


def test_determinism_top_k_public_shape_and_no_io(desk, monkeypatch):
    import builtins
    import socket
    from hermes_teammates import quota_snapshot
    from hermes_teammates.capability_router import recommend
    from hermes_teammates.teammates_config import parse

    roster = {name: role(instructions='private instructions', description='private description',
                         reasoning_effort='high') for name in ('z', 'b', 'm', 'a')}
    roster.update({'z_writer': writer(), 'a_writer': writer()})
    config = parse({'teammates': roster})
    reverse = parse({'teammates': dict(reversed(list(roster.items())))})
    snap = snapshot({GEMINI: pool()})
    metrics = {}
    before = deepcopy((config, snap, metrics))

    def forbidden(*args, **kwargs):
        raise AssertionError('recommendation attempted external access')

    with monkeypatch.context() as patch:
        patch.setattr(builtins, 'open', forbidden)
        patch.setattr(socket, 'create_connection', forbidden)
        patch.setattr(quota_snapshot, 'read_snapshot', forbidden)
        result = recommend(config, snap, metrics, now=NOW, capability='review_blind')
        again = recommend(reverse, snap, metrics, now=NOW, capability='review_blind')
    assert result == again
    assert (config, snap, metrics) == before
    assert set(result) == {'ok', 'capability', 'snapshot_age_seconds', 'snapshot_stale',
                           'recommended', 'ranked', 'excluded', 'same_family_fallback'}
    assert result['ok'] and result['capability'] == 'review_blind'
    assert names(result) == ['a', 'b', 'm']
    assert list(reasons(result)) == ['a_writer', 'z_writer']
    assert result['recommended'] == result['ranked'][0]
    row = result['recommended']
    assert set(row) == {'teammate', 'route', 'model', 'reasoning_effort', 'access', 'family',
                        'score', 'quota_unknown', 'quota', 'breakdown'}
    assert row['reasoning_effort'] == 'high'
    assert set(row['breakdown']) == {'pace_ratio', 'harvest_bonus', 'pass_rate', 'median_tokens',
                                     'runs_observed', 'efficiency'}
    assert 'private' not in repr(result)
    assert names(recommend(config, snap, metrics, now=NOW, capability='review_blind', top_k=1)) == ['a']
