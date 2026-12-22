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
