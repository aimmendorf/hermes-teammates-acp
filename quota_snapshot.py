"""Local, advisory ProviderRouter v1 snapshot. Never consult a provider or key store."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

MAX_BYTES = 64 * 1024
GEMINI = 'agy:Gemini Models'
PARTNERS = 'agy:Claude and GPT models'
CODEX = 'openai-codex'


def _timestamp(text):
    if not isinstance(text, str) or not re.fullmatch(r'\d{4}-\d\d-\d\d[Tt ]\d\d:\d\d(:\d\d(\.\d+)?)?(Z|[+-]\d\d:\d\d)', text):
        raise ValueError('invalid UTC timestamp')
    return datetime.fromisoformat(text.removesuffix('Z') + ('+00:00' if text.endswith('Z') else ''))


def _object(value):
    return value if isinstance(value, dict) else {}


def _token(value):
    return isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9_./:+-]{1,128}', value)


def _token_list(value):
    return (isinstance(value, list) and len(value) <= 32
            and all(isinstance(item, str) and re.fullmatch(r'[a-zA-Z0-9_./:@+-]{1,128}', item) for item in value))


def _utc_or_none(value):
    if not isinstance(value, str) or not value.endswith(('Z', '+00:00', '-00:00')):
        return None
    try:
        _timestamp(value)
    except (ValueError, OverflowError):
        return None
    return value


def _percentage(value):
    return type(value) in (int, float) and 0 <= value <= 100


def _paid(data):
    result = {}
    windows = ('5h', 'weekly', 'monthly')
    for key, value in data.items():
        if not (re.fullmatch(r'[a-zA-Z0-9_./:+ -]{1,128}', key) and key.strip()):
            continue
        if not isinstance(value, dict):
            continue
        group = value
        binding = group.get('binding')
        pool = {
            'source': group['source'] if _token(group.get('source')) else None,
            'error': group['error'] if _token(group.get('error')) else None,
            'retry_after_utc': _utc_or_none(group.get('retry_after_utc')),
            'binding': binding if binding in (*windows, 'exhausted') else None,
        }
        buckets = _object(group.get('buckets'))
        for window in windows:
            bucket = _object(buckets.get(window))
            effective = bucket.get('effective_pct')
            if not _percentage(effective):
                continue
            item = {'effective_pct': effective, 'reset_utc': _utc_or_none(bucket.get('reset_utc')),
                    'phantom_pct': 0.0}
            remaining = bucket.get('remaining_pct')
            if _percentage(remaining):
                item['remaining_pct'] = remaining
                item['phantom_pct'] = round(max(0.0, remaining - effective), 4)
            pool[window] = item
        phantom = group.get('phantom_5h_pct')
        pool['phantom_5h_pct'] = (phantom if _percentage(phantom)
                                  else pool.get('5h', {}).get('phantom_pct', 0.0))
        result[key] = pool
    return result


def _summary(data, age):
    gateway = _object(data.get('gateway'))
    swap = _object(_object(data.get('local')).get('llama_swap'))
    routes = _object(gateway.get('configured_routes'))
    free = _object(_object(routes.get('virtual_keys')).get('free-cloud'))
    result = {'age_seconds': max(0, int(age)), 'stale': False, 'paid': _paid(_object(data.get('paid')))}
    if _token(gateway.get('status')):
        result['gateway'] = gateway['status']
    if type(swap.get('paused')) is bool:
        models = swap.get('loaded_models')
        local = {'status': swap['status'] if _token(swap.get('status')) else 'unknown', 'paused': swap['paused'],
                 'loaded_models': models if _token_list(models) else []}
        if _token_list(swap.get('configured_models')):
            local['configured_models'] = swap['configured_models']
        result['llama_swap'] = local
    limit, duration = free.get('request_max_limit'), free.get('request_reset_duration')
    if type(limit) is int and 0 <= limit <= 2**63 - 1 and _token(duration):
        cloud = {'request_max_limit': limit, 'request_reset_duration': duration}
        for aliases in (routes.get('free_aliases'), free.get('free_aliases')):
            if _token_list(aliases) or (isinstance(aliases, dict) and len(aliases) <= 32
                                        and all(_token(k) and _token_list(v) for k, v in aliases.items())):
                cloud['free_aliases'] = aliases
                break
        result['free-cloud'] = cloud
    return result


def read_snapshot(path=None, *, now=None):
    """Return only allowlisted, fresh fields. A missing or unusable feed is not a routing failure."""
    try:
        if path is None:
            path = os.environ.get('PROVIDER_ROUTER_LATEST_SNAPSHOT')
        if path is None:
            path = Path(os.environ['LOCALAPPDATA']) / 'ProviderRouter' / 'latest-snapshot.json'
        path = Path(path)
        if path.as_posix().startswith('//') or not path.is_file():
            return None
        with path.open('rb') as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            return None
        data = _object(json.loads(raw.decode('utf-8')))
        if type(data.get('schema_version')) is not int or data['schema_version'] != 1:
            return None
        age = ((now or datetime.now(timezone.utc)) - _timestamp(data['observed_utc'])).total_seconds()
        if age > 600 or age < -60:
            return None
        return _summary(data, age)
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def quota_for(snapshot, route, model):
    if not snapshot or snapshot.get('stale'):
        return 'unknown'
    info = None
    if route == 'agy-acp' and isinstance(model, str):
        prefix = re.split(r'[/\\]+', model.strip().lower())[-1]
        if prefix.startswith('gemini'):
            info = snapshot['paid'].get(GEMINI)
        elif (prefix.startswith(('claude', 'gpt', 'chatgpt', 'codex', 'sonnet', 'opus', 'haiku'))
              or re.match(r'o\d+', prefix)):
            info = snapshot['paid'].get(PARTNERS)
    elif route in (CODEX, 'google-ai-ultra', 'anthropic'):
        info = snapshot['paid'].get(route)
    elif route in ('bifrost-local', 'bifrost-free') and 'gateway' in snapshot:
        key = 'llama_swap' if route == 'bifrost-local' else 'free-cloud'
        if key in snapshot:
            info = {'gateway': snapshot['gateway'], key: snapshot[key]}
    if not info:
        return 'unknown'
    return dict(info, age_seconds=snapshot['age_seconds'], stale=False)
