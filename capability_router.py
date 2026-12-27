"""Pure advisory capability routing over a parsed roster and supplied observations."""
import re
from datetime import datetime
from math import log10

from .quota_snapshot import anthropic_available, quota_for
from .route_policy import max_prompt_bytes
from .teammates_config import BIFROST_ROUTES, NATIVE_ROUTES
from .teammates_consent import MAX_CONTEXT_CHARS


_ACCESS_CAPABILITIES = {
    'scoped_write': ('write_small', 'write_agentic'),
    'read_only': ('review_blind', 'test_design', 'architect', 'debug'),
    'web_only': ('research_public',),
    'public_only': ('research_public',),
}
_READER_SPECIALTIES = (
    (('reviewer',), 'review_blind'),
    (('tester',), 'test_design'),
    (('architect',), 'architect'),
    (('debugger',), 'debug'),
)
_CYCLES = {'weekly': 604800, 'monthly': 2592000}
_UNKNOWN = (0.75, 1.0, True)


def _family(value, route=None):
    from .quota_snapshot import model_family
    family = model_family(value)
    if family:
        return family
    text = value.strip().casefold().replace('_', '-')
    parts = [p for p in re.split(r'[/\\]+', text) if p]
    if route == 'openai-codex':
        return 'openai'
    return re.split('[:@]', parts[-1] if parts else text, maxsplit=1)[0]


def _writer_families(roles, invalid, teammate, model, family):
    families = {_family(value) for value in (model, family) if value}
    if teammate is not None:
        role = roles.get(teammate)
        if teammate in invalid or not role or not role.get('model'):
            raise ValueError('Cannot resolve writer_teammate to a valid model')
        families.add(_family(role['model'], role.get('route')))
    return families


def _specialty_matches(name, role, capability):
    tags = role.get('capabilities')
    if tags is not None:
        return capability in tags
    if role['access'] == 'scoped_write':
        return role.get('staged_tool_writer') or capability != 'write_agentic' or not name.startswith('developer_routine')
    if role['access'] == 'read_only':
        for prefixes, specialty in _READER_SPECIALTIES:
            if name.startswith(prefixes):
                return capability == specialty
        return not name.startswith('researcher')
    return True


def _eligibility(name, role, capability, family, writers, payload_bytes, context_chars, file_count):
    access, route = role.get('access'), role.get('route')
    if capability not in _ACCESS_CAPABILITIES.get(access, ()):
        return 'access_mismatch'
    if not _specialty_matches(name, role, capability):
        return 'capability_mismatch'
    if (capability == 'write_agentic' and file_count is not None and file_count > 3
            and route != 'agy-acp' and not role.get('staged_tool_writer')):
        return 'requires_interactive'
    if family in writers:
        return 'same_family_as_writer'
    if context_chars and not (route == 'agy-acp' and access in ('read_only', 'scoped_write')
                              or route in NATIVE_ROUTES and access == 'read_only' or route == 'bifrost-local'):
        return 'context_unsupported'
    if context_chars is not None and context_chars > MAX_CONTEXT_CHARS:
        return 'context_too_large'
    if route in (*NATIVE_ROUTES, *BIFROST_ROUTES) and not role.get('staged_tool_writer'):
        if payload_bytes is not None and payload_bytes > max_prompt_bytes(role):
            return 'payload_too_large'
    return None


def _seconds(timestamp, now):
    if not timestamp:
        return None
    try:
        reset = datetime.fromisoformat(timestamp.replace('Z', '+00:00'))
        return (reset - now).total_seconds()
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


def _binding(quota):
    """When no binding is reported, use the most constrained known window."""
    if quota.get('binding') is not None:
        return quota['binding']
    known = (key for key in (*_CYCLES, '5h')
             if quota.get(key, {}).get('effective_pct') is not None)
    return min(known, key=lambda key: quota[key]['effective_pct'], default=None)


def _quota_gate(snapshot, route, quota, now, reserve):
    if route == 'anthropic' and not anthropic_available(snapshot, now):
        return 'provider_unavailable'
    if not snapshot or snapshot.get('stale'):
        return None
    if route in BIFROST_ROUTES:
        if snapshot.get('gateway') != 'online':
            return 'gateway_offline'
        if route == 'bifrost-local' and snapshot.get('llama_swap', {}).get('paused'):
            return 'gpu_paused'
        return None
    if quota == 'unknown':
        return None
    if quota.get('source') == 'cooldown':
        return 'cooldown'
    retry = _seconds(quota.get('retry_after_utc'), now)
    if retry is not None and retry > 0:
        return 'retry_after'
    if quota.get('error'):
        return 'quota_error'
    binding = _binding(quota)
    if binding == 'exhausted':
        return 'exhausted'
    effective = quota.get(binding, {}).get('effective_pct')
    if effective is not None and effective <= reserve:
        return 'reserve_floor'
    return None


def _clamp(value, low, high):
    return max(low, min(high, value))


def _quota_factors(route, quota, now):
    """Return pace, harvest multiplier and whether quota evidence is insufficient."""
    if quota == 'unknown':
        return _UNKNOWN
    if route == 'bifrost-local':
        return 1.0, 1.0, False
    if route == 'bifrost-free':
        return 1.1, 1.15, False

    binding = _binding(quota)
    if binding not in ('5h', 'weekly', 'monthly'):
        return _UNKNOWN
    if quota.get(binding, {}).get('effective_pct') is None:
        return _UNKNOWN

    # Short-window availability controls admission and harvest; long windows
    # measure spending pace. Prefer the binding long window when given.
    window = binding
    if binding == '5h':
        window = next((key for key in ('weekly', 'monthly') if quota.get(key, {}).get('effective_pct') is not None), None)
    pace = 1.0
    if window in _CYCLES:
        bucket = quota[window]
        seconds = _seconds(bucket.get('reset_utc'), now)
        if seconds is not None:
            time_pct = _clamp(100 * max(0, seconds) / _CYCLES[window], 1, 100)
            pace = _clamp(bucket['effective_pct'] / time_pct, 0.25, 2.5)

    bonus = 1.0
    short = quota.get('5h', {})
    if short.get('effective_pct', 0) > 25 and quota.get('phantom_5h_pct', 0) == 0:
        seconds = _seconds(short.get('reset_utc'), now)
        if seconds is not None and 0 < seconds < 7200:
            bonus = 1.35
        elif pace >= 0.95:
            bonus = 1.15
    return pace, bonus, False


def _breakdown(observations, pace, bonus):
    total = observations.get('total', 0)
    pass_rate = (observations.get('succeeded', 0) + 4) / (total + 5)
    median = observations.get('median_tokens')
    median = 100000 if median is None else max(10000, median)
    efficiency = pass_rate ** 2 / log10(median)
    return dict(pace_ratio=pace, harvest_bonus=bonus, pass_rate=pass_rate,
                median_tokens=median, runs_observed=total, efficiency=efficiency)


def recommend(config, snapshot, metrics, *, now, capability, writer_teammate=None,
              writer_model=None, writer_family=None, payload_bytes=None, context_chars=None,
              file_count=None, reserve_floor_pct=10, top_k=3, allow_same_family_fallback=False):
    """Rank eligible teammates without consulting a clock, provider, store or runner."""
    if config.get('global_config_errors'):
        return dict(ok=False, error='config_error', message='; '.join(config['global_config_errors']),
                    recommended=None, ranked=[], excluded=[], same_family_fallback=False)
    roles = config['teammates']
    invalid = config.get('invalid_teammates', {})
    writers = set()
    if capability in ('review_blind', 'test_design'):
        writers = _writer_families(roles, invalid, writer_teammate, writer_model, writer_family)
    blocked_families = set() if allow_same_family_fallback is True else writers
    eligible, fallback, excluded = [], [], []
    for name in sorted(roles.keys() | invalid.keys()):
        role = roles.get(name, {})
        route, model = role.get('route'), role.get('model')
        identity = dict(teammate=name, route=route, model=model)
        if name in invalid or not route or not model or not role.get('access'):
            excluded.append(dict(identity, reason='invalid_role'))
            continue
        family = _family(model, route)
        reason = _eligibility(name, role, capability, family, blocked_families,
                              payload_bytes, context_chars, file_count)
        if reason:
            excluded.append(dict(identity, reason=reason))
            continue
        quota = quota_for(snapshot, route, model)
        reason = _quota_gate(snapshot, route, quota, now, reserve_floor_pct)
        if reason:
            excluded.append(dict(identity, reason=reason))
            continue
        pool = fallback if family in writers else eligible
        pool.append((identity, family, quota))

    if eligible and fallback:
        excluded.extend(dict(identity, reason='same_family_as_writer') for identity, _, _ in fallback)
        excluded.sort(key=lambda row: row['teammate'])

    ranked = []
    for identity, family, quota in eligible or fallback:
        name, route, model = identity['teammate'], identity['route'], identity['model']
        role = roles[name]
        pace, bonus, unknown = _quota_factors(route, quota, now)
        observations = metrics.get((name, route, model), {})
        breakdown = _breakdown(observations, pace, bonus)
        score = round(pace * bonus * breakdown['efficiency'] * 100, 4)
        ranked.append(dict(identity, reasoning_effort=role.get('reasoning_effort'),
                           access=role['access'], family=family, score=score,
                           quota_unknown=unknown, quota=quota, breakdown=breakdown))

    ranked.sort(key=lambda row: (-row['score'], row['teammate']))
    ranked = ranked[:top_k]
    used_fallback = not eligible and bool(ranked)
    if used_fallback:
        for row in ranked:
            row['same_family_fallback'] = True
    return dict(ok=True, capability=capability, same_family_fallback=used_fallback,
                snapshot_age_seconds=snapshot.get('age_seconds') if snapshot else None,
                snapshot_stale=not snapshot or bool(snapshot.get('stale')),
                recommended=ranked[0] if ranked else None, ranked=ranked, excluded=excluded)
