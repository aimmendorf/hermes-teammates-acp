"""1.8: the bundled working playbook (teammates-workflow) registers next to the report skill and names only real
tools, error codes and roster fields."""
import re
from types import SimpleNamespace

from conftest import PLUGIN_ROOT

SKILL = PLUGIN_ROOT / 'skills/teammates-workflow/SKILL.md'
DESCRIPTION = 'Hermes Teammates: assign teammates, run Kanban card chains and approve Review'


def _ctx(**extra):
    return SimpleNamespace(get_config=lambda key, default: default, register_tool=lambda **kw: None,
                           register_command=lambda *args, **kwargs: None, **extra)


def test_recommend_registration_and_examples(plugin):
    import yaml
    ctx = _ctx()
    tools = {}
    ctx.register_tool = lambda **kw: tools.update({kw['name']: kw['schema']})
    plugin.register(ctx)
    name = 'teammates_recommend'
    assert name in yaml.safe_load((PLUGIN_ROOT / 'plugin.yaml').read_text())['provides_tools']
    params = tools[name]['parameters']
    assert params['required'] == ['capability']
    props = params['properties']
    assert props['top_k']['default'] == 3 and props['reserve_floor_pct']['default'] == 10
    assert set(props['capability']['enum']) == {'write_small', 'write_agentic', 'review_blind',
                                              'test_design', 'architect', 'debug', 'research_public'}
    for path in (SKILL, SKILL.parent / 'references/chains-and-routing.md'):
        text = path.read_text(encoding='utf-8')
        assert 'teammates_recommend(capability=' in text
        assert 'routine' in text and 'authorized' in text


def test_both_skills_register_report_first(plugin):
    calls = []
    plugin.register(_ctx(register_skill=lambda *args, **kwargs: calls.append((args, kwargs))))
    assert [args[0] for args, _ in calls] == ['teammates-report-problem', 'teammates-workflow']
    (name, path), kwargs = calls[1]
    assert path == SKILL and path.is_file()
    assert kwargs == dict(description=DESCRIPTION, frontmatter={'name': name, 'description': DESCRIPTION})


def test_workflow_skill_is_optional(plugin, tmp_path):
    calls = []
    assert plugin.register_workflow_skill(_ctx(register_skill=lambda *a, **k: calls.append(a)), root=tmp_path) is False
    assert calls == []
    def refuse(*args, **kwargs):
        raise ValueError('already registered')
    assert plugin.register_workflow_skill(_ctx(register_skill=refuse)) is False


def test_frontmatter_matches_the_registration():
    text = SKILL.read_text()
    assert text.split('---')[1].strip().splitlines() == ['name: teammates-workflow', f'description: "{DESCRIPTION}"']


def test_skill_names_only_real_tools_codes_and_fields(plugin):
    text = SKILL.read_text()
    manifest = (PLUGIN_ROOT / 'plugin.yaml').read_text()
    tools = set(re.search(r'^provides_tools: \[(.*)\]$', manifest, re.M).group(1).replace(' ', '').split(','))
    named = set(re.findall(r'\b(teammates?_[a-z_]+)\(', text)) | set(re.findall(r'`(teammates?_[a-z_]+)`', text))
    assert named and named <= tools, named - tools
    # Error codes: every backticked snake_case word that is not a tool, an argument or a Hermes name must be a code
    # the service returns through error('<code>').
    service = (PLUGIN_ROOT / 'teammates_service.py').read_text()
    returned = set(re.findall(r"error\('([a-z_]+)'", service))
    specs = plugin.teammates_tools.SPECS
    arguments = {key for _, properties, _ in specs.values() for key in properties}
    hermes = {'delegate_task', 'kanban_complete', 'kanban_unblock', 'push_completion', 'kanban_outcome', 'timed_out',
              'allow_gateway_injection'}
    words = set(re.findall(r'`([a-z]+(?:_[a-z]+)+)`', text)) - tools - arguments - hermes - {'reasoning_effort'}
    capabilities = set(specs['teammates_recommend'][1]['capability']['enum'])
    assert set(re.findall(r'capability="([a-z_]+)"', text)) <= capabilities
    words -= capabilities
    assert words and words <= returned, words - returned
    # Arguments the skill passes exist on the tool it passes them to.
    for tool, args in re.findall(r'`(teammates?_[a-z_]+)\(([^)]*)\)', text):
        for arg in re.findall(r'([a-z_]+)=', args):
            assert arg in specs[tool][1], f'{tool} has no argument {arg}'


def test_limits_the_skill_states_match_the_schemas(plugin):
    text = SKILL.read_text()
    assert plugin.teammates_tools.SPECS['teammate_assign'][1]['wait_seconds']['maximum'] == 300
    from conftest import PLUGIN_ROOT as root
    tools = (root / 'teammates_tools.py').read_text()
    assert '`wait_seconds` (up to 300)' in text and tools.count('minimum=0, maximum=300, default=0') >= 3
    assert 'creates 1-8 linked cards' in text and "'steps': _p('array', 'Cards in execution order.', minItems=1, maxItems=8" in tools
    assert '(1-8\n   finished runs' in text and 'minItems=1, maxItems=8, uniqueItems=True' in tools
    assert '(default 4, queued runs included)' in text
    assert re.search(r'^  max_live_runs: \{type: int, default: 4,', (root / 'plugin.yaml').read_text(), re.M)


def test_roster_fields_the_skill_names_exist(plugin):
    text = SKILL.read_text()
    named = {field for field in ('model', 'route', 'reasoning_effort') if f'`{field}`' in text}
    assert named == {'model', 'route', 'reasoning_effort'} and named <= plugin.teammates_config.FIELDS


def test_payload_limits_match_code_and_schemas(plugin):
    from hermes_teammates import route_policy, teammates_consent
    assert (route_policy.MAX_PROMPT_BYTES, route_policy.MAX_CODEX_PROMPT_BYTES) == (128 * 1024, 384 * 1024)
    assert (teammates_consent.MAX_CONTEXT_CHARS, teammates_consent.MAX_APPROVAL_BYTES) == (64000, 12000)
    modes = (SKILL.parent / 'references/supervised-modes.md').read_text(encoding='utf-8')
    for doc in (SKILL.read_text(encoding='utf-8'), modes):
        flat = ' '.join(doc.split())
        assert '384 KiB' in flat and '128 KiB' in flat and '64,000 characters' in flat
        assert 'at most 5 out-of-scope read attempts, each of which must fail' in flat
        assert 'a completed out-of-scope read' in flat and 'failed read after completion' not in flat
        assert 'abort immediately' not in flat
        assert 'abort the turn immediately' not in flat and 'fit in 128 KiB;' not in flat
    assert modes.count('12,000-byte') == 2
    specs = plugin.teammates_tools.SPECS
    for name in ('teammate_assign', 'teammate_request_changes'):
        properties = specs[name][1]
        assert '384 KiB total UTF-8 request; bifrost-local 128 KiB' in properties['read_paths']['description']
        # Ordinary roles share this argument: describe the supervised limit without a schema cap.
        assert 'at most 64000 characters on supervised routes' in properties['context']['description']
        assert 'maxLength' not in properties['context']
