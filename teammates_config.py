"""Pure, non-fatal validation of operator settings."""
import logging
import re
import threading

DEFAULTS = {'teammates': {}, 'lane': 'teammates', 'claim_ttl_seconds': 900,
            'max_live_runs': 4, 'followup_context_chars': 8000, 'notify_on_completion': False,
            'roster_file': '', 'trust_notice_routing': False, 'preview_root': ''}
ROSTER_FILE = '_roster_file'  # read() -> parse(): the file the roster came from, and any problem reading it
CAPABILITIES = ('write_small', 'write_agentic', 'review_blind', 'test_design', 'architect', 'debug', 'research_public')
FIELDS = {'description', 'instructions', 'toolsets', 'model', 'route', 'reasoning_effort', 'access', 'capabilities'}
ACCESS = ('read_only', 'web_only', 'scoped_write', 'public_only')
BIFROST_ROUTES = ('bifrost-local', 'bifrost-free')
# One admission flag and exactly one supervised handle per route/access pair.
BIFROST_MODES = {
    ('bifrost-local', 'read_only'): ('automatic_context', 'teammates.bifrost.review.v1'),
    ('bifrost-local', 'scoped_write'): ('staged_writer', 'teammates.bifrost.writer.v1'),
    ('bifrost-free', 'public_only'): ('automatic_public', 'teammates.bifrost.public.v1'),
}
NAME = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
# Bounded so that one explained teammate always fits the roster's reply budget.
TOOLSET = re.compile(r'^[!-~]{1,48}$')
MAX_TOOLSETS, MAX_LABEL = 24, 100
logger = logging.getLogger(__name__)
_logged_errors, _log_lock = set(), threading.Lock()


NATIVE_ROUTES = {'openai-codex': 'teammates', 'google-ai-ultra': 'teammates.google',
                 'anthropic': 'teammates.anthropic'}


def codex_writer_role(role):
    return (role.get('staged_writer') is True and not role.get('staged_tool_writer')
            and role.get('route') in tuple(NATIVE_ROUTES) and _writer_settings(role))


def staged_tool_writer_role(role):
    return (role.get('staged_tool_writer') is True and role.get('route') == 'openai-codex'
            and not any(role.get(key) for key in ('staged_writer', 'automatic_context', 'automatic_public', 'web_research'))
            and _writer_settings(role))


def _writer_settings(role):
    model = role.get('model')
    return (role.get('access') == 'scoped_write' and isinstance(model, str)
            and 0 < len(model) <= MAX_LABEL and model.isprintable() and model == model.strip()
            and not role.get('toolsets') and not role.get('reasoning_effort'))


def bifrost_kind(role):
    route, access = role.get('route'), role.get('access')
    if not isinstance(route, str) or not isinstance(access, str):
        return None
    mode = BIFROST_MODES.get((route, access))
    if not mode or role.get(mode[0]) is not True or role.get('reasoning_effort') is not None:
        return None
    if role.get('toolsets') is not None or 'web_research' in role:
        return None
    if any(flag in role and flag != mode[0] for flag, _ in BIFROST_MODES.values()):
        return None
    model = role.get('model')
    if not isinstance(model, str) or not re.fullmatch(r'[a-zA-Z0-9_.:/+@-]{1,100}', model):
        return None
    return mode[1]


def canonical_lane(value):
    """Match Hermes's assignee normalization (normalize_profile_name)."""
    return value.strip().lower() if value is not None else None


def blocking_errors(config, name):
    return config['global_config_errors'] or config['invalid_teammates'].get(name, [])


def parse(raw):
    errors, teammates, invalid = [], {}, {}
    if not isinstance(raw, dict):
        raw = {}
        errors.append('settings must be a dict')
    raw = dict(raw)
    loaded = raw.pop(ROSTER_FILE, None) or {}
    errors.extend(loaded.get('errors') or [])
    result = dict(DEFAULTS, roster_path=loaded.get('path'))
    if isinstance(raw.get('roster_file', ''), str):
        result['roster_file'] = raw.get('roster_file', '').strip()
    else:
        errors.append('roster_file: expected a file path; using the teammates setting')
    if type(raw.get('notify_on_completion', False)) is bool:
        result['notify_on_completion'] = raw.get('notify_on_completion', False)
    else:
        errors.append('notify_on_completion: expected boolean; using default')
    if type(raw.get('trust_notice_routing', False)) is bool:
        result['trust_notice_routing'] = raw.get('trust_notice_routing', False)
    else:
        errors.append('trust_notice_routing: expected boolean; using default')
    result['preview_root'] = raw.get('preview_root', '')
    for key in raw.keys() - DEFAULTS.keys():
        errors.append(f'unknown setting: {key}')
    for key, low, high in [('claim_ttl_seconds', 60, 86400), ('max_live_runs', 1, 16),
                           ('followup_context_chars', 0, 24000)]:
        value = raw.get(key, DEFAULTS[key])
        if type(value) is float and value.is_integer():
            value = int(value)  # JSON/YAML editors may hand back 900.0 for 900
        if type(value) is int and low <= value <= high:
            result[key] = value
        else:
            errors.append(f'{key}: expected integer {low}..{high}; using default')
    lane = raw.get('lane', 'teammates')
    if isinstance(lane, str) and canonical_lane(lane) not in {'', 'none', 'null', '-'}:
        result['lane'] = canonical_lane(lane)
    else:
        errors.append('lane: expected non-empty assignee other than none, null or -; using default')
    configured = raw.get('teammates', {})
    if not isinstance(configured, dict):
        errors.append('teammates must be a dict')
        configured = {}
    # A supervised roster cannot mix in a legacy role that inherits parent permissions.
    supervised = result['preview_root'] != '' or any(
        isinstance(row, dict) and ('access' in row or row.get('route') in ('agy-acp', *BIFROST_ROUTES))
        for row in configured.values())
    result['supervised'] = supervised
    # The flat list below also includes role diagnostics and clipping notices.
    result['global_config_errors'] = errors.copy()
    for name, values in configured.items():
        if not isinstance(name, str) or not NAME.fullmatch(name):
            label = str(name)[:300]
            errors.append(f'invalid teammate name: {label}')
            if not isinstance(name, str):
                result['global_config_errors'].append(errors[-1])
            invalid[label] = errors[-1:]
            continue
        if not isinstance(values, dict):
            errors.append(f'{name}: expected dict')
            invalid[name] = errors[-1:]
            continue
        start = len(errors)
        warnings = []
        teammate = {'description': '', 'instructions': '', 'toolsets': None,
                    'model': None, 'route': None, 'reasoning_effort': None}
        allowed = FIELDS | {'staged_tool_writer', 'automatic_context', 'staged_writer', 'web_research', 'automatic_public'} if supervised else FIELDS
        for key in values.keys() - allowed:
            errors.append(f'{name}: unknown key {key}')
        for key, limit in [('description', 300), ('instructions', 4000)]:
            value = values.get(key, '')
            if isinstance(value, str):
                teammate[key] = value[:limit]
                if len(value) > limit:
                    warnings.append(f'{name}.{key}: clipped to {limit}')
            else:
                errors.append(f'{name}.{key}: expected string')
        for key in ('model', 'route', 'reasoning_effort'):
            value = values.get(key)
            if isinstance(value, str) and not value.strip():
                value = None
            if value is None or isinstance(value, str) and len(value) <= MAX_LABEL:
                teammate[key] = value
            elif isinstance(value, str):
                errors.append(f'{name}.{key}: longer than {MAX_LABEL} characters')
            else:
                errors.append(f'{name}.{key}: expected string or None')
        if supervised:
            bifrost = teammate['route'] in BIFROST_ROUTES
            if bifrost:
                if not bifrost_kind(values) or 'toolsets' in values or 'reasoning_effort' in values:
                    errors.append(f'{name}: Bifrost requires matching access, model and one explicit opt-in; omit tools and effort')
                else:
                    flag, _ = BIFROST_MODES[teammate['route'], values['access']]
                    teammate[flag] = True
            elif 'automatic_public' in values or values.get('access') == 'public_only':
                errors.append(f'{name}: public_only and automatic_public require bifrost-free')
            if 'web_research' in values:
                if (values['web_research'] is not True or teammate['route'] != 'agy-acp'
                        or values.get('access') != 'web_only' or not teammate['instructions'].strip()):
                    errors.append(f'{name}.web_research: requires public instructions and AGY web_only')
                else:
                    teammate['web_research'] = True
            if 'staged_tool_writer' in values:
                if not staged_tool_writer_role(values) or values.keys() & {
                        'staged_writer', 'automatic_context', 'automatic_public', 'web_research', 'reasoning_effort', 'toolsets'}:
                    errors.append(f'{name}.staged_tool_writer: requires exclusive scoped_write on openai-codex')
                else:
                    teammate['staged_tool_writer'] = True
            if teammate['route'] in ('google-ai-ultra', 'anthropic') and (
                    not (values.get('automatic_context') is True or values.get('staged_writer') is True)
                    or values.keys() & {'toolsets', 'reasoning_effort'}):
                errors.append(f'{name}: requires tool-free automatic_context or staged_writer')
            if not bifrost and 'staged_writer' in values:
                if not codex_writer_role(values):
                    errors.append(f'{name}.staged_writer: requires scoped_write on a native route with an explicit '
                                  'model ID and no toolsets or reasoning effort')
                else:
                    teammate['staged_writer'] = True
            if not bifrost and 'automatic_context' in values:
                auto = values['automatic_context']
                if (type(auto) is not bool or teammate['route'] not in NATIVE_ROUTES
                        or values.get('access') != 'read_only' or teammate['reasoning_effort']):
                    errors.append(f'{name}.automatic_context: expected boolean on tool-free native read_only')
                else:
                    teammate['automatic_context'] = auto
            if values.get('toolsets') is not None:
                errors.append(f'{name}: omit toolsets in preview mode; access is explicit')
            if teammate['route'] not in ('agy-acp', *NATIVE_ROUTES, *BIFROST_ROUTES):
                errors.append(f'{name}.route: expected agy-acp, openai-codex, google-ai-ultra, anthropic, bifrost-local or bifrost-free')
            if teammate['route'] == 'agy-acp' and values.get('reasoning_effort') not in (
                    None, 'low', 'medium', 'high', 'xhigh'):
                errors.append(f'{name}.reasoning_effort: expected low, medium, high or xhigh')
            model = teammate['model']
            if not model or not model.isprintable() or model != model.strip():
                errors.append(f'{name}.model: supply an explicit model ID')
            if name.endswith('_backup'):
                primary = configured.get(name.removesuffix('_backup'))
                if (name.endswith('_backup_backup') or not isinstance(primary, dict)
                        or primary.get('access') != values.get('access')):
                    errors.append(f'{name}: backup requires a primary with matching access')
            if values.get('access') not in ACCESS:
                errors.append(f'{name}.access: expected one of {ACCESS}')
            else:
                teammate['access'] = values['access']
        if 'capabilities' in values:
            tags = values['capabilities']
            if (isinstance(tags, list) and tags and all(tag in CAPABILITIES for tag in tags)
                    and len(set(tags)) == len(tags)):
                teammate['capabilities'] = list(tags)
            else:
                errors.append(f'{name}.capabilities: expected a list of distinct values from {CAPABILITIES}')
        toolsets = values.get('toolsets')
        if toolsets is None or (isinstance(toolsets, list) and 0 < len(toolsets) <= MAX_TOOLSETS and
                               all(isinstance(t, str) and TOOLSET.fullmatch(t.strip()) for t in toolsets)):
            teammate['toolsets'] = [t.strip() for t in toolsets] if toolsets is not None else None
        else:
            errors.append(f'{name}.toolsets: expected 1-{MAX_TOOLSETS} toolset names, each 1-48 printable ASCII characters without spaces')
        teammates[name] = teammate
        if len(errors) > start:
            invalid[name] = errors[start:]
        errors.extend(warnings)
    # Validate dependencies only after both roles have been parsed, in either order.
    if supervised:
        for name in teammates:
            if name.endswith('_backup') and name not in invalid and name.removesuffix('_backup') in invalid:
                errors.append(f'{name}: backup requires a valid primary')
                invalid[name] = errors[-1:]
    with _log_lock:
        for message in errors:
            if message not in _logged_errors:
                _logged_errors.add(message)
                logger.warning('%s', message)
    result.update(teammates=teammates, invalid_teammates=invalid, config_errors=errors)
    return result


def read(ctx, load_file=None):
    """This profile's settings. When roster_file is set, the roster comes from that file (via load_file)
    instead of the teammates setting; the resolved path and any read problem go to parse()."""
    values = {key: ctx.get_config(key, default) for key, default in DEFAULTS.items()}
    path = values['roster_file']
    if load_file is not None and isinstance(path, str) and path.strip():
        values['teammates'], error, resolved = load_file(path.strip())
        values[ROSTER_FILE] = {'path': resolved, 'errors': [error] if error else []}
    return values
