"""Opt-in, single-attempt Chat Completions. No native tools or alternate providers."""
import ctypes
import json
import os
import re
import tempfile
from pathlib import Path

from .acp_lifecycle import AcpLifecycle, Refused
from .acp_scope import Workspace
from .codex_writer import _FORMAT, _RULES, _changes, _materialize, _unique_object
from .review_artifacts import data_dir, publish
from .route_policy import PromptTooLarge, max_prompt_bytes
from .teammates_config import BIFROST_MODES, bifrost_kind

_LOCAL = 'local-llama-swap'
_PAUSED = 'gpu_paused: Bifrost local GPU paused'
_INVALID = 'Invalid Bifrost response'
_POLICY = 'Bifrost route or governance unavailable'


def _directory():
    override = os.environ.get('BIFROST_SPEC_DIR')
    if override:
        # Reject UNC (including mixed Windows separators) before accessing the path.
        if override.replace('\\', '/').startswith('//'):
            raise Refused(_POLICY)
        return Path(override)
    return Path(os.environ['LOCALAPPDATA']) / 'ProviderRouter' / 'bifrost'


class _Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]


def _unlock(path):
    """PowerShell ConvertFrom-SecureString: hex DPAPI blob, UTF-16LE plaintext."""
    raw = bytes.fromhex(path.read_text(encoding='ascii'))
    buf = ctypes.create_string_buffer(raw)
    encrypted = _Blob(len(raw), ctypes.addressof(buf))
    clear = _Blob()
    # Current user, no optional entropy, CRYPTPROTECT_UI_FORBIDDEN. No shell or key cache.
    api = ctypes.windll
    if not api.crypt32.CryptUnprotectData(ctypes.byref(encrypted), None, None, None, None, 1, ctypes.byref(clear)):
        raise Refused('Bifrost key unavailable')
    try:
        if not clear.data or not 0 < clear.size <= 4096:
            raise Refused('Bifrost key unavailable')
        key = ctypes.string_at(clear.data, clear.size).decode('utf-16-le')
        if not re.fullmatch(r'[!-~]+', key):
            raise Refused('Bifrost key unavailable')
        return key
    finally:
        if clear.data:
            ctypes.memset(clear.data, 0, clear.size)
            api.kernel32.LocalFree(ctypes.c_void_p(clear.data))


def _endpoint(host, port):
    # Construct, never resolve, the sole permitted address. No userinfo, path or proxy.
    if host != '127.0.0.1' or type(port) is not int or not 1 <= port <= 65535:
        raise Refused(_POLICY)
    return f'http://127.0.0.1:{port}'


def _model(plan):
    model = plan['model']
    if plan['route'] == 'bifrost-local':
        return _LOCAL + '/' + model.removeprefix(_LOCAL + '/')
    return model


def _free_target(target, allowed_providers, allowed_models):
    """Validate one qualified destination, including nested model IDs such as @cf/openai/..."""
    if not isinstance(target, str):
        raise Refused(_POLICY)
    provider, _, alias = target.partition('/')
    if not provider or not alias or provider == _LOCAL or provider not in allowed_providers:
        raise Refused(_POLICY)
    config = allowed_providers[provider]
    network = config.get('network_config')
    models = config.get('allowed_models')
    if (not isinstance(network, dict) or type(network.get('max_retries')) is not int
            or network['max_retries'] != 0 or not isinstance(models, list)
            or alias not in models or alias not in allowed_models):
        raise Refused(_POLICY)


def _validate_free(spec, model):
    keys = spec.get('virtual_keys')
    policy = keys.get('free-cloud') if isinstance(keys, dict) else None
    providers = spec.get('providers')
    if not isinstance(policy, dict) or policy.get('tier') != 'free-cloud' or not isinstance(providers, dict):
        raise Refused(_POLICY)
    allowed = policy.get('allowed_providers')
    models = policy.get('allowed_models')
    limit = policy.get('request_max_limit')
    if (not isinstance(allowed, list) or _LOCAL in allowed or not isinstance(models, list)
            or type(limit) is not int or not 0 < limit <= 500 or policy.get('request_reset_duration') != '1h'):
        raise Refused(_POLICY)
    eligible = {}
    for name in allowed:
        config = providers.get(name) if isinstance(name, str) else None
        if not isinstance(config, dict) or config.get('tier') != 'free-cloud':
            raise Refused(_POLICY)
        eligible[name] = config

    if not isinstance(model, str) or not model:
        raise Refused(_POLICY)
    if '/' in model:
        _free_target(model, eligible, models)
        return
    # Send the alias unchanged. Bifrost, not this client, selects a destination.
    aliases = spec.get('routing_aliases')
    rule = aliases.get(model) if isinstance(aliases, dict) else None
    if not isinstance(rule, dict) or rule.get('virtual_key') != 'free-cloud':
        raise Refused(_POLICY)
    fallbacks = rule.get('fallbacks', [])
    if not isinstance(fallbacks, list):
        raise Refused(_POLICY)
    _free_target(rule.get('primary'), eligible, models)
    for target in fallbacks:
        _free_target(target, eligible, models)


def _target(plan):
    root = _directory()
    spec = json.loads((root / 'spec.json').read_bytes(), object_pairs_hook=_unique_object)
    gateway = spec['gateway']
    if gateway['enforce_governance_header'] is not True or gateway['disable_content_logging'] is not True:
        raise Refused(_POLICY)
    base = _endpoint(gateway.get('host', '127.0.0.1'), gateway.get('port', 8080))
    if plan['route'] != 'bifrost-local':
        _validate_free(spec, plan['model'])
        return base, None, root / 'free-cloud.dpapi'

    policy = spec['virtual_keys']['local-only']
    alias = _model(plan).partition('/')[2]
    if not alias or policy['tier'] != 'local' or policy['allowed_providers'] != [_LOCAL]:
        raise Refused(_POLICY)
    config = spec['providers'][_LOCAL]
    network = config['network_config']
    if (config['tier'] != 'local' or type(network['max_retries']) is not int or network['max_retries'] != 0
            or not isinstance(config['allowed_models'], list)
            or not {'*', alias}.intersection(config['allowed_models'])):
        raise Refused(_POLICY)
    url = network['base_url']
    swap = _endpoint('127.0.0.1', int(url.rsplit(':', 1)[-1]))
    if url != swap or swap == base:
        raise Refused(_POLICY)
    return base, swap, root / 'local-only.dpapi'


def request_body(plan, files):
    """Serialize an allowlist, never a plan/card/parent. Checked again at dispatch."""
    writer = plan['access'] == 'scoped_write'
    instructions = plan['instructions']
    if plan['route'] == 'bifrost-free':
        brief = {k: plan[k] for k in ('goal', 'public_brief')}
    else:
        brief = {k: plan.get(k) for k in ('goal', 'context', 'acceptance_check', 'feedback', 'read_paths')}
        brief['files'] = {k: data.decode('utf-8') for k, data in files.items()}
        if writer:
            brief['writable_paths'] = plan['writable_paths']
            brief['new_paths'] = [n for n in plan['writable_paths'] if n not in files]
            instructions = _RULES + instructions
    messages = [{'role': 'system', 'content': instructions}] if instructions else []
    messages.append({'role': 'user', 'content': json.dumps(brief, ensure_ascii=False)})
    body = {'model': _model(plan), 'stream': False, 'messages': messages}
    if writer:
        body['response_format'] = {'type': 'json_schema', 'json_schema': {
            k: _FORMAT[k] for k in ('name', 'strict', 'schema')}}
    payload = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()
    if len(payload) > max_prompt_bytes(plan):
        raise PromptTooLarge
    return payload


class _Usage:
    def __init__(self, usage):
        prompt, output, total = (usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens'))
        cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        reasoning = (usage.get('completion_tokens_details') or {}).get('reasoning_tokens')
        if (any(type(n) is not int or n < 0 or n >= 2**63
                for n in (prompt, output, total, cached, reasoning) if n is not None)
                or prompt + output != total or not total or (cached or 0) > prompt or (reasoning or 0) > output):
            raise Refused('Invalid Bifrost usage')
        self.counts = {'tokens_input': prompt - (cached or 0), 'tokens_output': output, 'tokens_total': total,
                       'tokens_cache_read': cached, 'tokens_cache_write': None, 'tokens_reasoning': reasoning,
                       'usage_source': 'final', 'usage_issue': None}

    def receipt(self):
        return self.counts.copy()


async def _post(client, base, path, payload, local):
    # Use a fresh client per turn. No redirects, cookies from other requests, or retry loops.
    key = _unlock(path)
    headers = {'x-bf-vk': key, 'Content-Type': 'application/json', 'Accept-Encoding': 'identity'}
    async with client.stream('POST', base + '/v1/chat/completions', headers=headers, content=payload) as response:
        if local and response.status_code == 503:
            raise Refused(_PAUSED)
        if response.status_code == 429:
            raise Refused('Bifrost rate limited (429)')
        if response.status_code != 200:
            raise Refused('Bifrost request refused')
        data = bytearray()
        async for chunk in response.aiter_raw():
            if len(data) + len(chunk) > 4 * 1024 * 1024:
                raise Refused(_INVALID)
            data.extend(chunk)
    result = json.loads(data, object_pairs_hook=_unique_object)
    # Neither a malicious echo nor an upstream error body belongs in artifacts or the ledger.
    if key in str(result):
        raise Refused(_INVALID)
    return result


async def _request(attempt, plan, payload):
    import httpx
    base, swap, path = _target(plan)
    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False)
    async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False,
                                 timeout=plan['time_limit_seconds']) as client:
        if swap:
            async with client.stream('GET', swap + '/health') as status:
                if status.status_code != 200:
                    raise Refused(_PAUSED if status.status_code == 503 else _POLICY)
            client.cookies.clear()
        if attempt.cancel.is_set():
            raise Refused('Bifrost cancelled')
        result = await _post(client, base, path, payload, bool(swap))
    attempt.client.usage = _Usage(result['usage'])
    served = result['model']
    if not isinstance(served, str) or not re.fullmatch(r'[a-zA-Z0-9_.:/+@-]{1,256}', served):
        raise Refused(_INVALID)
    if swap and served not in (_model(plan), _model(plan).removeprefix(_LOCAL + '/')):
        raise Refused('Bifrost local model mismatch')
    choice, = result['choices']
    message = choice['message']
    text = message['content']
    if (choice['finish_reason'] != 'stop' or message['role'] != 'assistant' or message.get('tool_calls')
            or message.get('function_call') or message.get('refusal') or not isinstance(text, str)
            or not text.strip() or '\0' in text or attempt.cancel.is_set()):
        raise Refused(_INVALID)
    if not swap:
        return f"Requested: {plan['model']} | Served: {served}\n{text}"
    return text


class BifrostRunner(AcpLifecycle):
    def __init__(self, provider, kind):
        super().__init__()
        self.provider, self.kind = provider, kind

    @property
    def binding(self):
        return self.provider, self.kind

    def supports(self, plan):
        if (bifrost_kind(plan) != self.kind or plan['route'] != self.provider or plan['tools']
                or plan.keys() & {'edit_plan', 'follow_up', 'source_run_ids'}):
            return False
        reads, writes = plan['read_paths'], plan['writable_paths']
        if self.provider == 'bifrost-free':
            return (plan['input_visibility'] == 'public' and bool(plan.get('public_brief', '').strip())
                    and not (reads or writes or plan['preview_root'] or plan['source_snapshot'])
                    and not plan.keys() & {'source_root', 'context'})
        return (plan['input_visibility'] == 'private' and 'public_brief' not in plan
                and bool(writes) == (plan['access'] == 'scoped_write')
                and bool(plan['preview_root']) == bool(reads or writes)
                and set(plan['source_snapshot']) == set(reads + writes) and not set(reads).intersection(writes))

    async def _turn(self, attempt, plan):
        try:
            if self.provider == 'bifrost-free':
                attempt.client.text = [await _request(attempt, plan, request_body(plan, {}))]
                return
            with tempfile.TemporaryDirectory(dir=data_dir('workspaces')) as parent:
                stage = Workspace(parent, plan)
                text = await _request(attempt, plan, request_body(plan, stage.expected))
                stage.verify()
                if plan['access'] == 'scoped_write':
                    summary, changes = _changes(text, stage)
                    _materialize(stage, changes, attempt.cancel)
                    text = publish(attempt.handle, stage, summary, attempt.cancel)
                attempt.client.text = [text]
        except Refused:
            raise
        except (OSError, ValueError, TypeError, AttributeError, KeyError, RuntimeError) as exc:
            raise Refused('Bifrost configuration or response unavailable') from exc


def runners():
    return {kind: BifrostRunner(route, kind) for (route, _), (_, kind) in BIFROST_MODES.items()}


def runner_for(host, role):
    kind = bifrost_kind(role)
    runner = getattr(host, 'bifrost', {}).get(kind)
    if type(runner) is BifrostRunner and runner.binding == (role['route'], kind):
        return runner
    return None
