"""Package loading and isolated pinned-Hermes fixtures."""
import importlib.util
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
# Run with the Python of a Hermes checkout (its venv), or point HERMES_SOURCE at the checkout to import it from there.
if os.environ.get('HERMES_SOURCE'):
    sys.path.insert(0, os.environ['HERMES_SOURCE'])


@pytest.fixture(autouse=True)
def hermes_home(monkeypatch, tmp_path):
    monkeypatch.setenv('HERMES_HOME', str(tmp_path / 'hermes'))
    monkeypatch.setenv('PROVIDER_ROUTER_LATEST_SNAPSHOT', str(tmp_path / 'no-snapshot'))
    # HERMES_HOME beneath the system profile still shares its board. Pin Kanban independently.
    monkeypatch.setenv('HERMES_KANBAN_HOME', str(tmp_path / 'hermes'))
    for key in ('HERMES_KANBAN_WORKSPACES_ROOT', 'HERMES_KANBAN_ATTACHMENTS_ROOT'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv('HERMES_KANBAN_DB', raising=False)
    monkeypatch.delenv('HERMES_KANBAN_BOARD', raising=False)


@pytest.fixture
def no_agy_boot(monkeypatch, desk):
    if sys.platform == 'win32':
        from unittest.mock import Mock

        from hermes_teammates import win_job

        forbidden = Mock(side_effect=AssertionError('non-AGY route acquired AGY boot mutex'))
        monkeypatch.setattr(win_job, 'startup_mutex', forbidden)
        yield
        forbidden.assert_not_called()
    else:
        yield


def load_plugin():
    if 'hermes_teammates' not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            'hermes_teammates', PLUGIN_ROOT / '__init__.py',
            submodule_search_locations=[str(PLUGIN_ROOT)])
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    return sys.modules['hermes_teammates']


# Pytest's package setup otherwise imports the hyphenated root as bare __init__.
# Reuse the explicitly loaded package for that collection-only alias.
sys.modules.setdefault('__init__', load_plugin())


@pytest.fixture
def plugin():
    return load_plugin()


class FakeLifecycle:
    def __init__(self):
        self.requests = []
        self.state = 'RUNNING'
        self.summary = 'done'
        self.fail_launch = False
        self.waits = []
        self.steers = []
        self.cancels = []

    def launch(self, request):
        from agent.subagent_lifecycle import SubagentHandle
        self.requests.append(request)
        if self.fail_launch:
            raise ValueError('launch broke')
        return SubagentHandle(1, request.correlation_id, 'session', request.correlation_id,
                              1.0, 'fake', 'fake-model', 'leaf', 1, 'fake-capability')

    def status(self, handle):
        return SimpleNamespace(state=self.state)

    def wait(self, handle, *, timeout_seconds):
        self.waits.append(timeout_seconds)
        return SimpleNamespace(state=self.state, timed_out=self.state == 'RUNNING')

    def result(self, handle):
        return SimpleNamespace(handle=handle, terminal_state=self.state,
                               ready=self.state in {'SUCCEEDED', 'FAILED', 'INTERRUPTED', 'CANCELLED'}, summary=self.summary,
                               error_message='broken' if self.state == 'FAILED' else None,
                               result_hash='hash', completed_at=3.0)

    def steer(self, handle, text):
        self.steers.append(text)
        return True

    def cancel(self, handle, *, reason):
        self.cancels.append(reason)
        return SimpleNamespace(accepted=True, state='CANCEL_REQUESTED')


@pytest.fixture
def rig(plugin, tmp_path):
    from hermes_teammates.teammates_host import HermesHost
    from hermes_teammates.teammates_service import TeammatesService
    from hermes_teammates.teammates_store import Store
    import sqlite3

    raw = {'teammates': {'worker': {'instructions': 'Be careful'}, 'other': {}},
           'claim_ttl_seconds': 60}
    lifecycle = FakeLifecycle()
    ctx = SimpleNamespace(subagent_lifecycle=lifecycle)
    host = HermesHost(ctx)
    host.spawn_paused = lambda: False
    host.lane_is_profile = lambda lane: False
    host.features = lambda: {'reasoning_effort': False, 'route': None,
                             'steer': 'no', 'follow_up': 'digest'}
    path = tmp_path / 'runs.db'
    def factory():
        return Store(sqlite3.connect(path, timeout=10))
    service = TeammatesService(host, factory, lambda: raw)
    # Most tests drive finalization explicitly; monitor tests opt into the actual thread.
    service.start_monitor = lambda *args: None
    return SimpleNamespace(service=service, host=host, lifecycle=lifecycle, raw=raw, store=factory)


@pytest.fixture
def desk(rig):
    from hermes_cli.plugins_context import PluginContext
    from hermes_teammates import teammates_tools as tools
    rig.raw['teammates'] = {'worker': dict(route='openai-codex', model='example',
                                         access='read_only', instructions='Inspect carefully.')}
    rig.host.completion_target = lambda: ('key', False)
    rig.host.features = lambda: dict(route='provider', reasoning_effort=False)
    rig.host.ctx.ask_choice = object.__new__(PluginContext).ask_choice
    rig.host.kanban.create_board('check-board')
    with rig.host.connection(board='check-board') as conn:
        card = rig.host.kanban.create_task(conn, title='Private title', body='PRIVATE', assignee='teammates')
    args = dict(teammate='worker', goal='Inspect the input.', kanban_task=card, board='check-board',
                time_limit_seconds=60, acceptance_check='Identify any omissions.')
    plans, prompts = [], []

    def runner(plan, run_id):
        plans.append(plan)
        return rig.lifecycle.launch(SimpleNamespace(correlation_id=run_id, **plan))

    def call(name='teammate_assign', owner='owner', **params):
        return json.loads(tools.handler(name, lambda: rig.service)({**args, **params}, session_id=owner))

    def stage(**params):
        return call(preview=True, request_approval=True, **params)

    def choose(ref, answer=1, **overrides):
        from hermes_cli.plugin_choices import bind_asker
        from hermes_cli.plugin_command_dispatch import invoke_plugin_command
        def answerer(question, labels):
            prompts.append(question)
            return labels[answer] if isinstance(answer, int) else answer
        context = dict(session_id='owner', session_key='key', platform='local')
        with bind_asker(answerer):
            cmd = tools.approval_command(lambda: rig.service)
            return json.loads(invoke_plugin_command(cmd, ref, **{**context, **overrides}))

    def snapshot():
        with rig.host.connection(board='check-board') as conn:
            return {table: [tuple(row) for row in conn.execute('SELECT * FROM ' + table)]
                    for table in ('tasks', 'task_runs', 'task_comments', 'task_events')}

    return SimpleNamespace(**locals())


@pytest.fixture
def selected_tree(monkeypatch):
    import subprocess
    from bench.drivers import hermes_cell
    from bench.slice2 import hermes
    tree = Path(os.environ.get('HERMES_SOURCE', str(Path(sys.executable).parents[2])))
    if not (tree / '.venv/bin/python').exists():
        pytest.skip('Hermes venv absent (CI)')
    sha = subprocess.check_output(['git', '-C', str(tree), 'rev-parse', 'HEAD'], text=True).strip()
    # Approved revisions by SHA, whatever the checkout directory is called.
    approved = {'1078a4e5f363472c43a50c6738e47e54eab2940c', '3b63f7b0a4c7beb9eadbce2f15b9da75d01f5065'}
    assert sha in approved, 'Hermes acceptance tree drift'
    monkeypatch.setattr(hermes, 'HERMES', tree)
    monkeypatch.setattr(hermes, 'HERMES_SHA', sha)
    monkeypatch.setattr(hermes_cell, 'HERMES', tree)
    return tree

@pytest.fixture
def project_repo():
    def init(root):
        git = root / '.git'
        (git / 'objects').mkdir(parents=True)
        (git / 'refs' / 'heads').mkdir(parents=True)
        (git / 'HEAD').write_bytes(b'ref: refs/heads/main\n')
        return str(root)
    return init
