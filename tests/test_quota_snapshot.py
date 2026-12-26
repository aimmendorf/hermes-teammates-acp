"""Exercise the frozen bridge through public, supervised handlers."""
import json
from datetime import datetime, timedelta, timezone

import pytest
import test_consent

ready = test_consent.ready


def feed(seconds=0):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    paid = {}
    for key, percent in [('agy:Gemini Models', 75), ('agy:Claude and GPT models', 0), ('openai-codex', 40)]:
        buckets = {'weekly': {'effective_pct': percent, 'reset_utc': stamp}}
        if key.startswith('agy:'):
            buckets['5h'] = {'effective_pct': 90.25, 'reset_utc': None}
        paid[key] = {'binding': 'weekly', 'buckets': buckets, 'error': None, 'title': 'PRIVATE'}
    cap = {'request_max_limit': 10, 'request_reset_duration': '1h', 'key': 'PRIVATE'}
    return {'schema_version': 1, 'observed_utc': stamp, 'paid': paid,
            'gateway': {'status': 'online', 'configured_routes': {'virtual_keys': {'free-cloud': cap}}},
            'local': {'llama_swap': {'status': 'idle', 'paused': True, 'loaded_models': ['example']}}}


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    path = tmp_path / 'latest.json'
    monkeypatch.setenv('PROVIDER_ROUTER_LATEST_SNAPSHOT', str(path))
    path.write_text(json.dumps(feed()), encoding='utf-8')
    return path


def test_preview_and_roster(ready, bridge):
    plan = ready.stage()
    assert plan['quota'] != 'unknown'
    assert plan['quota']['weekly']['effective_pct'] == 40
    assert plan['quota']['binding'] == 'weekly' and not plan['quota']['stale']
    assert plan['quota']['weekly']['reset_utc'] and plan['quota']['age_seconds'] >= 0
    value = ready.rig.service.roster('owner')
    assert value['teammates'][0]['quota']['weekly'] == plan['quota']['weekly']
    assert value['provider_status']['llama_swap']['paused'] is True
    text = ready.tools.render_roster(value)
    assert '40%' in text and 'paused' in text and 'online' in text and '75%' in text
    assert 'PRIVATE' not in str(value)
    ref = test_consent.approve(ready)
    bridge.write_text(json.dumps(feed(99)), encoding='utf-8')
    assert ready.call(preview_id=ref)['ok']  # telemetry is not an authorization input


def test_model_mapping(bridge, desk):
    from hermes_teammates.quota_snapshot import quota_for, read_snapshot

    snapshot = read_snapshot(bridge)
    for model, pct in [('Gemini-Helium', 75), ('claude-high', 0), ('GPT-5', 0)]:
        value = quota_for(snapshot, 'agy-acp', model)
        assert value['weekly']['effective_pct'] == pct and value['5h']['effective_pct'] == 90.25
    assert quota_for(snapshot, 'agy-acp', 'other') == 'unknown'
    assert quota_for(snapshot, 'unmapped', '') == 'unknown'
    local = quota_for(snapshot, 'bifrost-local', 'local')
    assert local['gateway'] == 'online' and local['llama_swap']['loaded_models'] == ['example']
    free = quota_for(snapshot, 'bifrost-free', None)
    assert free['free-cloud'] == {'request_max_limit': 10, 'request_reset_duration': '1h'}
    assert free['gateway'] == 'online' and 'PRIVATE' not in str(snapshot)


@pytest.mark.parametrize('invalid', [None, b'{', b'\xff', b'[]', b' ' * 65537, 2, True, 'bad', 'stale', 'future'])
def test_unknown_for_invalid_feed(ready, bridge, invalid):
    if invalid is None:
        bridge.unlink()
    elif isinstance(invalid, bytes):
        bridge.write_bytes(invalid + json.dumps(feed()).encode())
    else:
        data = feed({'stale': 601, 'future': -65}.get(invalid, 0))
        if isinstance(invalid, int):
            data['schema_version'] = invalid
        if invalid == 'bad':
            data['observed_utc'] = 'not a timestamp'
        bridge.write_text(json.dumps(data), encoding='utf-8')
    assert ready.stage()['quota'] == 'unknown'
    assert ready.rig.service.roster('owner')['teammates'][0]['quota'] == 'unknown'


def test_status_trim_before_roles(ready, bridge):
    roles = ready.rig.raw['teammates']
    roles.update({f'role{i}': dict(roles['worker'], description='x' * 200) for i in range(28)})
    value = ready.rig.service.roster('owner')
    assert len(json.dumps(value, ensure_ascii=False)) <= 16000
    assert len(value['teammates']) == len(roles)
    assert 'provider_status' not in value or any('quota' not in role for role in value['teammates'])


@pytest.mark.parametrize('offset, fresh', [(600, True), (601, False), (-60, True), (-61, False)])
def test_exact_limits_and_default_path(desk, tmp_path, monkeypatch, offset, fresh):
    from hermes_teammates.quota_snapshot import MAX_BYTES, read_snapshot

    monkeypatch.delenv('PROVIDER_ROUTER_LATEST_SNAPSHOT')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    file = tmp_path / 'ProviderRouter/latest-snapshot.json'
    file.parent.mkdir()
    data = feed()
    file.write_bytes(json.dumps(data).encode().ljust(MAX_BYTES))
    now = datetime.fromisoformat(data['observed_utc']) + timedelta(seconds=offset)
    assert (read_snapshot(now=now) is not None) == fresh


@pytest.fixture
def five_pool_feed():
    data = feed()
    paid = data['paid']
    paid['agy:Gemini Models'].update(source='agy', phantom_5h_pct=3.5)
    paid['agy:Gemini Models']['buckets']['5h']['remaining_pct'] = 99
    paid['agy:Claude and GPT models']['buckets']['5h']['remaining_pct'] = 95.123456
    paid['google-ai-ultra'] = {
        'source': 'google-api', 'binding': 'monthly', 'error': None,
        'buckets': {'monthly': {'effective_pct': 25, 'remaining_pct': 20,
                                'reset_utc': data['observed_utc']}},
    }
    paid['anthropic'] = {
        'source': 'cooldown', 'error': 'poll_failed', 'binding': 'exhausted',
        'retry_after_utc': '2030-01-01T00:00:00Z', 'buckets': {},
    }
    return data


def test_alias_groups_and_pause_without_status(bridge, desk):
    from hermes_teammates.quota_snapshot import read_snapshot
    data = feed()
    aliases = {'group': ['org/model', 'free-a']}
    data['gateway']['configured_routes']['free_aliases'] = aliases
    del data['local']['llama_swap']['status']
    bridge.write_text(json.dumps(data), encoding='utf-8')
    snapshot = read_snapshot()
    assert snapshot['free-cloud']['free_aliases'] == aliases
    assert snapshot['llama_swap']['paused']


def test_all_paid_pools_and_phantom(bridge, desk, five_pool_feed):
    from hermes_teammates.quota_snapshot import quota_for, read_snapshot

    bridge.write_text(json.dumps(five_pool_feed), encoding='utf-8')
    snapshot = read_snapshot(bridge)
    paid = snapshot['paid']
    assert set(paid) == set(five_pool_feed['paid'])
    gemini = quota_for(snapshot, 'agy-acp', 'Gemini-test')
    assert gemini['source'] == 'agy' and gemini['phantom_5h_pct'] == 3.5
    assert gemini['5h'] == {'effective_pct': 90.25, 'remaining_pct': 99,
                            'reset_utc': None, 'phantom_pct': 8.75}
    partner = quota_for(snapshot, 'agy-acp', 'Claude-test')
    assert partner['5h']['phantom_pct'] == partner['phantom_5h_pct'] == 4.8735
    codex = quota_for(snapshot, 'openai-codex', None)
    assert codex['weekly']['phantom_pct'] == codex['phantom_5h_pct'] == 0.0
    assert 'remaining_pct' not in codex['weekly'] and 'buckets' not in codex
    google = quota_for(snapshot, 'google-ai-ultra', None)
    assert google['binding'] == 'monthly' and google['source'] == 'google-api'
    assert google['monthly'] == {'effective_pct': 25, 'remaining_pct': 20,
                                 'reset_utc': five_pool_feed['observed_utc'], 'phantom_pct': 0.0}
    assert google['error'] is None and google['retry_after_utc'] is None
    cooldown = quota_for(snapshot, 'anthropic', 'claude-test')
    assert cooldown['source'] == 'cooldown' and cooldown['error'] == 'poll_failed'
    assert cooldown['binding'] == 'exhausted' and cooldown['phantom_5h_pct'] == 0.0
    assert cooldown['retry_after_utc'] == '2030-01-01T00:00:00Z'
    assert cooldown['age_seconds'] >= 0 and cooldown['stale'] is False
    assert quota_for(dict(snapshot, stale=True), 'anthropic', None) == 'unknown'
    assert 'PRIVATE' not in str(snapshot)


def test_empty_and_additional_paid_pools(bridge, desk):
    from hermes_teammates.quota_snapshot import quota_for, read_snapshot

    data = feed()
    data['paid']['Future Pool:group 2'] = {}
    data['paid']['anthropic'] = {'error': 'poll_failed', 'buckets': {
        '5h': {'effective_pct': 0, 'remaining_pct': 10, 'reset_utc': None}}}
    data['paid']['openai-codex']['buckets']['monthly'] = {'effective_pct': 80}
    bridge.write_text(json.dumps(data), encoding='utf-8')
    snapshot = read_snapshot(bridge)
    empty = snapshot['paid']['Future Pool:group 2']
    assert empty == {'binding': None, 'source': None, 'error': None,
                     'retry_after_utc': None, 'phantom_5h_pct': 0.0}
    assert quota_for(snapshot, 'Future Pool:group 2', None) == 'unknown'
    assert quota_for(snapshot, 'google-ai-ultra', None) == 'unknown'
    assert snapshot['paid']['openai-codex']['monthly']['effective_pct'] == 80
    failed = quota_for(snapshot, 'anthropic', None)
    assert failed['error'] == 'poll_failed' and failed['5h']['phantom_pct'] == 10


@pytest.mark.parametrize('nested', [False, True])
def test_optional_model_and_alias_lists(bridge, desk, nested):
    from hermes_teammates.quota_snapshot import quota_for, read_snapshot

    data = feed()
    data['local']['llama_swap']['configured_models'] = ['example', 'org/model:2']
    routes = data['gateway']['configured_routes']
    target = routes['virtual_keys']['free-cloud'] if nested else routes
    target['free_aliases'] = ['free-a', 'free-b']
    bridge.write_text(json.dumps(data), encoding='utf-8')
    snapshot = read_snapshot(bridge)
    local = quota_for(snapshot, 'bifrost-local', None)['llama_swap']
    assert local['configured_models'] == ['example', 'org/model:2']
    assert local['loaded_models'] == ['example'] and local['paused'] is True
    free = quota_for(snapshot, 'bifrost-free', None)['free-cloud']
    assert free['free_aliases'] == ['free-a', 'free-b']
    assert free['request_max_limit'] == 10 and 'PRIVATE' not in str(snapshot)


@pytest.mark.parametrize('bad_list', [None, 'PRIVATE value', ['PRIVATE value'], [False], ['x'] * 33])
def test_malformed_lists_keep_status_and_limits(bridge, desk, bad_list):
    from hermes_teammates.quota_snapshot import read_snapshot

    data = feed()
    data['local']['llama_swap'].update(loaded_models=bad_list, configured_models=bad_list)
    data['gateway']['configured_routes']['free_aliases'] = bad_list
    bridge.write_text(json.dumps(data), encoding='utf-8')
    snapshot = read_snapshot(bridge)
    swap = snapshot['llama_swap']
    assert swap['paused'] is True and swap['status'] == 'idle'
    assert not swap.get('loaded_models') and 'configured_models' not in swap
    assert snapshot['free-cloud'] == {'request_max_limit': 10, 'request_reset_duration': '1h'}
    assert 'PRIVATE' not in str(snapshot)


def test_malformed_fields_are_isolated_and_sanitized(bridge, desk, five_pool_feed):
    from hermes_teammates.quota_snapshot import read_snapshot

    data = five_pool_feed
    paid = data['paid']
    for name in ('', '   ', 'PRIVATE\nkey', 'PRIVATE<key>', 'x' * 129):
        paid[name] = {'source': 'PRIVATE'}
    paid['Bad fields'] = {
        'source': 'PRIVATE value', 'error': {'message': 'PRIVATE'}, 'binding': ['weekly'],
        'retry_after_utc': '2025-02-30T00:00:00Z', 'phantom_5h_pct': True,
        'buckets': {
            '5h': {'effective_pct': 50, 'remaining_pct': 60, 'reset_utc': 'PRIVATE'},
            'weekly': {'effective_pct': False}, 'monthly': {'effective_pct': 101},
            'PRIVATE': {'effective_pct': 10},
        },
    }
    paid['Other pool'] = {
        'source': 'x' * 129, 'error': 'PRIVATE message', 'binding': 'PRIVATE',
        'retry_after_utc': '2025-01-01T00:00:00+02:00', 'phantom_5h_pct': -1,
        'buckets': {'5h': {'effective_pct': 30, 'remaining_pct': 110}, 'weekly': []},
    }
    bridge.write_text(json.dumps(data), encoding='utf-8')
    snapshot = read_snapshot(bridge)
    pools = snapshot['paid']
    assert len(pools) == 7 and pools['openai-codex']['weekly']['effective_pct'] == 40
    assert pools['anthropic']['error'] == 'poll_failed'
    for name in ('Bad fields', 'Other pool'):
        pool = pools[name]
        assert all(pool[field] is None for field in ('source', 'error', 'binding', 'retry_after_utc'))
        assert 'weekly' not in pool and 'monthly' not in pool
    assert pools['Bad fields']['5h']['reset_utc'] is None
    assert pools['Bad fields']['phantom_5h_pct'] == 10
    assert pools['Other pool']['phantom_5h_pct'] == 0.0
    assert 'remaining_pct' not in pools['Other pool']['5h']
    assert 'PRIVATE' not in str(snapshot)
