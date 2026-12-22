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


def _paid(data):
    result = {}
    for key in (GEMINI, PARTNERS, CODEX):
        group = _object(data.get(key))
        if group.get('error'):
            continue
        windows = ('weekly',) if key == CODEX else ('5h', 'weekly')
        buckets = {}
        for window in windows:
            bucket = _object(_object(group.get('buckets')).get(window))
            pct, reset = bucket.get('effective_pct'), bucket.get('reset_utc')
            if type(pct) not in (int, float) or not 0 <= pct <= 100:
                continue
            if reset is not None:
                _timestamp(reset)
            buckets[window] = {'effective_pct': pct, 'reset_utc': reset}
        binding = group.get('binding')
        if buckets and (binding is None or binding in windows):
            result[key] = dict(binding=binding, **buckets)
    return result


def _summary(data, age):
    gateway = _object(data.get('gateway'))
    swap = _object(_object(data.get('local')).get('llama_swap'))
    routes = _object(gateway.get('configured_routes'))
    free = _object(_object(routes.get('virtual_keys')).get('free-cloud'))
    result = {'age_seconds': max(0, int(age)), 'stale': False, 'paid': _paid(_object(data.get('paid')))}
    if _token(gateway.get('status')):
        result['gateway'] = gateway['status']
    models = swap.get('loaded_models')
    if (_token(swap.get('status')) and type(swap.get('paused')) is bool
            and isinstance(models, list) and len(models) <= 32 and all(_token(m) for m in models)):
        result['llama_swap'] = {'status': swap['status'], 'paused': swap['paused'], 'loaded_models': models}
    limit, duration = free.get('request_max_limit'), free.get('request_reset_duration')
    if type(limit) is int and 0 <= limit <= 2**63 - 1 and _token(duration):
        result['free-cloud'] = {'request_max_limit': limit, 'request_reset_duration': duration}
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
        prefix = model.lower()
        if prefix.startswith('gemini'):
            info = snapshot['paid'].get(GEMINI)
        elif prefix.startswith(('claude', 'gpt')):
            info = snapshot['paid'].get(PARTNERS)
    elif route == CODEX:
        info = snapshot['paid'].get(CODEX)
    elif route in ('bifrost-local', 'bifrost-free') and 'gateway' in snapshot:
        key = 'llama_swap' if route == 'bifrost-local' else 'free-cloud'
        if key in snapshot:
            info = {'gateway': snapshot['gateway'], key: snapshot[key]}
    if not info:
        return 'unknown'
    return dict(info, age_seconds=snapshot['age_seconds'], stale=False)
